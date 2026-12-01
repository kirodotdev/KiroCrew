"""The product CLI's self-invocation recognizer, shared below its two callers.

Which argv word launches the product CLI (``kirocrew``, a path or glob that expands to it,
``python -m kiro_crew``), what operand words that CLI receives, and where its SUBCOMMAND
slot is. The argv floor's subcommand predicates (``argv_floor_self``) and the shell reader's
operand-binding gate (``shell_normalizer``) both read it, so it sits below both and imports
neither: only the lexical owners (``shell_normalizer_walk``, ``_redirects``, ``_programs``,
``_escapes``) and the name vocabulary. Every definition here moved whole from one of those
two callers, which re-export each name.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from . import shell_normalizer_programs as _programs
from .call_views import once_per_call
from .shell_normalizer_escapes import _decode_printf_escapes
from .shell_normalizer_globs import _glob_could_expand_to
from .shell_normalizer_programs import _PYTHON_PROGRAM_RE
from .shell_normalizer_redirects import _REDIRECT_START_RE
from .shell_normalizer_walk import (
    _CONTROL_OPERATOR_RE,
    _EMPTY_SUBST_RE,
    _LOCAL_ASSIGN_RE,
    _SHELL_WRAPPER_CHARS,
    _VAR_USE_RE,
    _debracket,
    _ends_argv,
    _redirect_consumes_next,
    _resolve_param_defaults,
    _split_glued_operators,
    _strip_redirect,
    _substitution_depth_delta,
)
from .vocabulary import _SELF_PROGRAM_RE, _SELF_PROGRAM_SPELLINGS


@once_per_call()
def _normalize_operand(token: str) -> str:
    """A token reduced to the text the shell will actually pass along.

    Removes quoting, an attached redirection and empty substitutions, and truncates at
    the first control operator -- every wrapper that can sit on an operand without
    changing what the shell hands to the program.  Used for both the credential verb and
    the kill target, so a wrapper closed in one place cannot reopen in the other.

    The operator is a boundary, not a trailing nuisance: in ``<verb>;echo ok`` the shell
    passes ``<verb>`` and starts a new command, so stripping only from the END leaves the
    operand unrecognisable while the shell still runs it.
    """
    token = _resolve_param_defaults(token.strip(_SHELL_WRAPPER_CHARS))
    token = _EMPTY_SUBST_RE.sub("", token)
    token = _debracket(_strip_redirect(token).strip(_SHELL_WRAPPER_CHARS))
    return _CONTROL_OPERATOR_RE.split(token, 1)[0].strip(_SHELL_WRAPPER_CHARS)


# The product name as a WHOLE program name (bare or the tail of a path), which is
# what distinguishes ``bin/kirocrew token`` from ``cd kirocrew-wt-x``.


@once_per_call()
def _is_self_program(token: str) -> bool:
    """True if *token* names the Kiro Crew CLI itself, bare or via a path.

    Also true when the name carries a shell GLOB the shell would expand to the
    executable -- ``./bin/kiro[c]rew``, ``kiro?rew``, ``kiro*rew``.
    """
    base = _programs._program_basename(token)
    if _SELF_PROGRAM_RE.match(base):
        return True
    return _glob_could_expand_to(base, _SELF_PROGRAM_SPELLINGS)


#: Module path of the product package, for the ``python -m kiro_crew ... token`` form.
#: Underscored, because that is the IMPORT name — `_SELF_PROGRAM_SPELLINGS` covers the
#: console script (`kirocrew`, `kiro-crew`) and deliberately does not admit `_`, since no
#: executable is spelled that way.
_SELF_MODULE_SPELLINGS = ("kiro_crew",)


#: The import name as it appears INSIDE a ``-c`` payload, for the VERB-GATED module check
#: (``_is_self_module_invocation``): the package named plus a ``token`` argv word is the
#: ``-m`` form written longhand. Deliberately NOT the inline-program gate, which asks for
#: the mint surface: the package name alone is in every ``src/kiro_crew/`` path a patch
#: script mentions as DATA.
_SELF_IMPORT_RE = re.compile(r"\bkiro_crew\b")


def _self_cli_operands(
    tokens: "list[str]",
    i: int,
    *,
    glued_words: bool,
    keep_options: bool = False,
    keep_empty: bool = False,
) -> "list[str]":
    """Non-flag operand words the product CLI at program index *i* receives, in order.

    A token that stays a ``-``/``--`` word after quote/redirect normalization is a
    global flag and is skipped -- the self-protection top-level flags are all
    valueless (``-v``/``--verbose`` count, ``--no-jail`` bool), so a skipped flag
    never hides an operand behind it. A shell redirection (and its separate
    target, if any) is removed from argv by the shell and is skipped too, so
    ``kirocrew 2>/tmp/x restart`` still reads ``restart`` as the leading operand.
    Quoting is resolved by ``_normalize_operand``; the walk stops at the argv
    boundary so a chained later command's words are not attributed here.

    With *glued_words*, the word a redirection is glued to (``restart>/tmp/log``) is
    read as the operand the shell passes. Without it the whole token is skipped: the
    dequoted token cannot show whether a separator in its target was live
    (``status>x&&kirocrew restart``), so the floor matches either reading.

    With *keep_options*, the ``-`` words and a quoted empty word are kept too, for a
    grammar that consumes values; *keep_empty* also keeps a word empty after expansion.
    """
    operands: "list[str]" = []
    depth = 0
    skip_target = False
    for later in tokens[i + 1 :]:
        is_redirect, expects_target = _redirect_consumes_next(later)
        if skip_target:
            # A separate redirection target (``> FILE``) is a filename: its bytes are
            # data, not an argv boundary, so a quoted ``;``/``|`` in it (``> 'a;b'``)
            # must NOT end the scan. Consume it without the boundary/depth bookkeeping.
            skip_target = False
            continue
        if keep_options and not later:
            # A quoted empty word (``""``) is an argument a value option takes, not a boundary.
            operands.append(later)
            continue
        if is_redirect:
            # The redirection operator itself is not an operand and never ends the argv.
            skip_target = expects_target
            if not glued_words or _REDIRECT_START_RE.match(later):
                continue
            later = _strip_redirect(later)
        operand = _normalize_operand(later)
        # ANSI-C ($'...') and locale ($"...") quoting: shlex strips the quotes
        # but leaves the leading ``$``, so a flag hidden as ``$'-v'`` / the hex
        # ``$'\x2d\x76'`` reads as a non-flag operand and shoves the subcommand
        # to second place. Drop the ``$`` and decode the escapes to the value the
        # shell actually passes -- the same de-quoting _program_basename already
        # does for the program name.
        if operand.startswith("$") and not operand.startswith(("$(", "${")):
            operand = _decode_printf_escapes(operand[1:])
        if (operand or keep_empty) and (keep_options or not operand.startswith("-")):
            operands.append(operand)
        depth += _substitution_depth_delta(later)
        if depth <= 0 and _ends_argv(later):
            break
        depth = max(depth, 0)
    return operands


class _SelfModuleScan(NamedTuple):
    """One token list's normalized forms plus its module-flag stop index.

    ``norm[j]`` is what :func:`_normalize_operand` makes of token *j*, and ``stops[j]``
    is the first index at or after *j* where the module-flag scan in
    :func:`_self_module_name_index` stops.  Both are computed once per token list so
    the scan does not repeat them for every interpreter token in it.
    """

    norm: "list[str]"
    stops: "list[int]"


def _is_self_module_flag(tok: str) -> bool:
    """True where the module-flag scan in :func:`_self_module_name_index` stops.

    The attached spelling only stops when the regex actually matches: ``-msomething``
    that is not our module is an ordinary interpreter flag and the scan continues past
    it, so the regex is part of the stop condition rather than a check made after it.
    """
    return tok == "-m" or (
        tok.startswith("-m") and len(tok) > 2 and bool(_SELF_IMPORT_RE.search(tok[2:]))
    )


def _self_module_flag_scan(tokens: "list[str]") -> "_SelfModuleScan":
    """Precompute one token list's normalized forms and module-flag stop indexes.

    ``_self_module_name_index`` walked forward from each interpreter token to the first
    module flag, normalizing every token it passed.  Called once per interpreter token
    by ``_self_program_index``, that made the self-protection floor QUADRATIC in token
    count: a command of interpreter words with no module flag among them re-walked and
    re-normalized the whole tail every time.  Measured on the floor path, with one
    product word present so its keyword gate opens: 0.03 s / 0.12 s / 0.49 s / 1.92 s
    at 250 / 500 / 1000 / 2000 tokens -- about 4x per doubling, which reaches the
    gateway's loop watchdog well inside a command an agent could emit.  Both passes
    here are single and linear.
    """
    limit = len(tokens)
    norm = [_normalize_operand(token).strip("\"'") for token in tokens]
    stops = [limit] * (limit + 1)
    for index in range(limit - 1, -1, -1):
        stops[index] = index if _is_self_module_flag(norm[index]) else stops[index + 1]
    return _SelfModuleScan(norm=norm, stops=stops)


def _self_module_name_index(tokens: "list[str]", i: int, scan: "_SelfModuleScan") -> "int | None":
    """Index of the product module-name token in a ``python -m kiro_crew ...``
    invocation whose interpreter is at *i*, or None.

    Handles the separate (``-m kiro_crew``) and attached (``-mkiro_crew``) spellings,
    scanning past other interpreter flags. The ``-c`` inline-program form has no
    positional subcommand token (the program builds its own argv), so it is left to
    the credential-mint import gate rather than matched here.

    *scan* is REQUIRED, and must be :func:`_self_module_flag_scan` of the same *tokens*.
    It is not optional-with-a-fallback on purpose: this function is called once per
    token by a loop over those tokens, so a caller that could omit the scan could
    silently reintroduce the quadratic this precompute exists to remove.  Requiring it
    makes that a type error instead of a performance regression nobody notices.
    """
    limit = len(tokens)
    j = scan.stops[i + 1]
    if j >= limit:
        return None
    if scan.norm[j] == "-m":
        nxt = scan.norm[j + 1] if j + 1 < limit else ""
        return j + 1 if _SELF_IMPORT_RE.search(nxt) else None
    return j  # attached -mkiro_crew


def _self_program_index(tokens: "list[str]", i: int, scan: "_SelfModuleScan") -> "int | None":
    """The argv index whose trailing operands the product CLI receives when the token
    at *i* launches it: *i* itself for the direct ``kirocrew`` form, or the module-name
    index for ``python -m kiro_crew``; else None.

    *scan* is threaded through to :func:`_self_module_name_index` and is required for
    the reason given there.
    """
    if _is_self_program(tokens[i]):
        return i
    if _PYTHON_PROGRAM_RE.match(_programs._program_basename(tokens[i])):
        return _self_module_name_index(tokens, i, scan)
    return None


def _self_cli_leaf_prescan(tokens: "list[str]") -> "tuple[_SelfModuleScan, dict[str, str]]":
    """The module-flag scan and the literal ``NAME=value`` assignments that a ``$VAR``
    product invocation resolves through (``CLI=kirocrew; $CLI chat ...``), computed once
    for :func:`_self_subcommand_start`."""
    literals: "dict[str, str]" = {}
    for piece in _split_glued_operators(tokens):
        m = _LOCAL_ASSIGN_RE.match(piece)
        if m and m.group(2):
            literals[m.group(1)] = _normalize_operand(m.group(2))
    return _self_module_flag_scan(tokens), literals


def _self_subcommand_start(
    tokens: "list[str]", i: int, scan: "_SelfModuleScan", literals: "dict[str, str]"
) -> "int | None":
    """Index where the product CLI's subcommand begins when the program word at *i*
    launches the product, else None. Resolves the direct ``kirocrew`` form, a ``$VAR``
    assigned the product in this command, the ``python -m kiro_crew`` module form, and a
    ``uvx <self>`` / ``uv run <self>`` launcher, so a literal leaf subcommand after any of
    them makes its operands data in the alternative frame too (gpt)."""
    spi = _self_program_index(tokens, i, scan)  # direct kirocrew, or python -m kiro_crew
    if spi is not None:
        return spi + 1
    m = _VAR_USE_RE.fullmatch(tokens[i])
    if m:
        value = literals.get(m.group(1) or m.group(2), "")
        if value and _is_self_program(value):
            return i + 1
    # A launcher (``uvx``, ``uv run``, ``pipx run [--spec <pkg>]``): the same reading the
    # mint side uses decides which later word is the product it runs.
    for j in range(i + 1, min(i + 5, len(tokens))):
        if _is_self_program(_normalize_operand(tokens[j])) and _launched_self_program(tokens, j):
            return j + 1
    return None


def _launched_self_program(tokens: "list[str]", i: int) -> bool:
    """True when the self-program word at *i* is RUN by a launcher that forwards its argv as the
    product -- ``uvx`` / ``pipx`` at ``i - 1``, or ``uv run`` / ``pipx run`` at ``i - 2`` -- so
    its first operand fills the product's verb slot even though the launcher holds argv[0]
    (``uvx kirocrew "$(printf token)"`` mints, as `_self_subcommand_start` already reads on the
    leaf-data side)."""
    if i >= 1 and _programs._program_basename(tokens[i - 1]).lower() in ("uvx", "pipx"):
        return True
    if (
        i >= 2
        and tokens[i - 1] == "run"
        and _programs._program_basename(tokens[i - 2]).lower() in ("uv", "pipx")
    ):
        return True
    # ``pipx run --spec <pkg> <self>``: the value of ``--spec`` names the package, the word
    # after it is the program pipx runs.
    return (
        i >= 4
        and tokens[i - 2] == "--spec"
        and tokens[i - 3] == "run"
        and _programs._program_basename(tokens[i - 4]).lower() == "pipx"
    )
