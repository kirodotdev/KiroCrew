"""Frame readers for the quote-literal twin: words, bindings and stdin scripts.

Split out of :mod:`self_mint_twin`, which re-exports every name here.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_VARIABLE_USE_RE = re.compile(r"\$(?:\{([A-Za-z_]\w*)|([A-Za-z_]\w*)\b)")


def _variable_uses(text: str) -> "dict[str, int]":
    """How many times each variable name occurs in *text*."""
    uses: "dict[str, int]" = {}
    for match in _VARIABLE_USE_RE.finditer(text):
        name = match.group(1) or match.group(2)
        uses[name] = uses.get(name, 0) + 1
    return uses


class _MintFrame(NamedTuple):
    """One shell layer's source, the source with enclosing bindings, and whether
    it is a shell wrapper payload rather than an interpreter/substitution body."""

    source: str
    bound: str
    shell: bool = True


class _MintFrameView(NamedTuple):
    """The frame-local reading the mint predicate and its carve-out share."""

    frames: "tuple[_MintFrame, ...]"
    context_safe: bool
    base_count: int
    bindings: "dict[str, str]"


def _frame_words(command: object) -> "list[str]":
    """*command*'s argv with the quote removal of the shell that parses it."""
    from .shell_normalizer_walk import _dequote_token

    return [_dequote_token(word.raw) for word in command.argv]  # type: ignore[attr-defined]


def _frame_program_index(words: "list[str]") -> int:
    """The first word after a simple command's assignment prefix."""
    index = 0
    while index < len(words) and re.match(r"^[A-Za-z_]\w*=", words[index]):
        index += 1
    return index


def _starts_self_function(commands: "list[object]") -> bool:
    """Whether the first command is a function definition named for the CLI."""
    from .vocabulary import _SELF_PROGRAM_RE

    if not commands:
        return False
    command = commands[0]
    words = _frame_words(command)
    if not words:
        return False
    if command.separator == "(" and _SELF_PROGRAM_RE.fullmatch(words[0]):  # type: ignore[attr-defined]
        return True
    return bool(words[0] == "function" and len(words) > 1 and _SELF_PROGRAM_RE.fullmatch(words[1]))


def _defines_self_function(commands: "list[object]") -> bool:
    """Whether any command defines a function named for the CLI."""
    return any(_starts_self_function([command]) for command in commands)


def _resolve_direct_text(text: str, direct: "dict[str, str]") -> str:
    """*text* with only the literally bound variable names replaced."""

    def replace(match: "re.Match[str]") -> str:
        name = match.group(1) or match.group(2)
        return direct.get(name, match.group(0))

    return _VARIABLE_USE_RE.sub(replace, text)


def _payload_mentions_self(payload: str, direct: "dict[str, str]") -> bool:
    """Whether a nested payload names the CLI after its own quote removal."""
    from .shell_normalizer import _self_tokens
    from .vocabulary import _SELF_NAME_RE, _SELF_PROGRAM_RE

    resolved = _resolve_direct_text(payload, direct)
    return any(
        _SELF_PROGRAM_RE.fullmatch(token) or _SELF_NAME_RE.search(token)
        for token in _self_tokens(resolved, resolve=False)
    )


def _payload_missing_bindings(payload: str, bound: "frozenset[str]") -> bool:
    """Whether *payload* reads a variable no enclosing frame binds."""
    return any(
        (match.group(1) or match.group(2)) not in bound
        for match in _VARIABLE_USE_RE.finditer(payload)
    )


_READ_LEADING_KEYWORDS = frozenset({"{", "then", "else", "do", "!"})


def _read_bindings(commands: "list[object]") -> "dict[str, str]":
    """Bindings a ``read NAME ... <<< word`` command gives its enclosing shell.

    Bash gives one name every field and, with several names, gives the last name
    every field after the earlier ones. Only the plain ``-r``/``-s`` forms are
    modelled; an option that changes the field count, delimiter or destination
    leaves the names unresolved rather than guessed.
    """
    found: "dict[str, str]" = {}
    for command in commands:
        words = _frame_words(command)
        index = _frame_program_index(words)
        if words[index : index + 1] == ["function"] and "{" in words[index:]:
            index = words.index("{", index)
        while index < len(words) and words[index] in _READ_LEADING_KEYWORDS:
            # A read in a brace group, a function body or a compound clause runs in
            # this shell once reached; reading it as run keeps the refusal.
            index = _frame_program_index(words[index + 1 :]) + index + 1
        if index >= len(words) or words[index] != "read":
            continue
        args = words[index + 1 :]
        names: "list[str]" = []
        plain = True
        skip = False
        for arg in args:
            if skip:
                skip = False
                continue
            if arg in {"-p", "-a", "-t", "-n", "-N", "-d", "-u", "-i", "-e"}:
                plain = False
                skip = True
            elif arg in {"-r", "-s"}:
                continue
            elif arg.startswith("-"):
                plain = False
            else:
                names.append(arg)
        if not plain or not names:
            continue
        stdin_value = None
        for operator, target in command.redirects:  # type: ignore[attr-defined]
            raw = operator.raw
            if raw.startswith("<<<") and target is not None:
                # Bash applies redirections left to right, so the last
                # here-string is the one ``read`` receives.
                stdin_value = target.raw
            elif raw.lstrip("0").startswith("<") and not raw.lstrip("0").startswith("<>"):
                # A later ``<file`` or heredoc replaces the here-string as stdin.
                stdin_value = None
        if stdin_value is None:
            continue
        from .shell_normalizer_walk import _dequote_token

        value = _dequote_token(stdin_value).strip()
        if "\x01" in value:
            # A substitution's output is unknown here; read it as the mint verb, so a
            # CLI frame that runs the value keeps its refusal.
            value = value.replace("\x01", "token")
        if len(names) == 1:
            found[names[0]] = value
        else:
            fields = value.split()
            for offset, name in enumerate(names[:-1]):
                found[name] = fields[offset] if offset < len(fields) else ""
            rest = fields[len(names) - 1 :]
            found[names[-1]] = " ".join(rest)
    return found


_STDIN_PATH_RE = re.compile(r"(?:^|/)(?:dev/stdin|dev/fd/0|proc/(?:self|thread-self|\d+)/fd/0)$")


def _is_stdin_path(word: str) -> bool:
    """Whether *word* names standard input once ``.``, ``..`` and repeated ``/`` are
    folded (``/dev/./stdin``, ``//dev/fd//0``); a relative spelling ending in one of
    these names counts too, as its working directory is unknown here."""
    import posixpath

    return bool(_STDIN_PATH_RE.search(posixpath.normpath(word))) if word else False


def _shell_reads_stdin(command: object) -> bool:
    """Whether a shell command reads its script from standard input."""
    words = _frame_words(command)
    index = _frame_program_index(words)
    if index >= len(words):
        return False
    program = words[index].rsplit("/", 1)[-1]
    if program not in {"bash", "sh"}:
        return False
    args = words[index + 1 :]
    if not args or "-s" in args:
        return True
    if "-c" in args:
        return False
    operands = [arg for arg in args if not arg.startswith("-")]
    if operands and _is_stdin_path(operands[0]):
        return True  # ``bash [options] [--] /dev/stdin [args]`` runs stdin
    return not operands
