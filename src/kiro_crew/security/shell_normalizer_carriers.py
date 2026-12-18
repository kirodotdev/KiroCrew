"""Shell text reader: the carrier view the glued-separator check reads.

:func:`_every_carrier_source` is every shell-carrier payload (``sh -c``, ``bash -lc``,
``eval`` and the carriers nested in them) a line holds, read from the one payload walk
:mod:`kiro_crew.security.shell_normalizer` makes, which records each frame's carriers with
:func:`_glued_carrier_payloads`. Only the glued-separator twin read in
:mod:`kiro_crew.security.deny_gate_twins` asks for it.

Part of :mod:`kiro_crew.security.shell_normalizer`, which re-exports these names. Every
name of that module is read through it when called, so a test that patches the reader
reaches this module too.
"""

from __future__ import annotations

from .shell_normalizer_programs import _NESTED_SHELL_VERBS
from .shell_normalizer_walk import _iter_shell_chars


def _reader():  # type: ignore[no-untyped-def]
    """:mod:`kiro_crew.security.shell_normalizer`, through the package's lazy submodule seam
    (the reader imports this module, so it is read when called)."""
    from . import _submodule

    return _submodule("shell_normalizer")


def _line_plain_for_data_consumer_exemption(tokens: "list[str]", source: str) -> bool:
    """Whether the data-consumer exemption may apply to *source* at all. The exemption
    (``echo eval '<script>'`` prints, it does not run) is sound ONLY when the printed text can
    reach nowhere a shell reads -- and stdout can be redirected from elsewhere on the line
    (``exec >f; echo eval '<script>'; . f``), so the test is on the WHOLE line, fail closed:

    - no redirect operator of any kind (``>`` ``>>`` ``<`` ``<>`` ``>&`` ``<&`` ``&>`` and the
      fd forms all carry an active ``<`` or ``>``), no pipe (``|``), no process substitution,
      no command substitution or backtick, and no ``( )`` / ``{ }`` grouping or function
      definition -- every one of these shows up as an active ``< > | ( ) { }`` or backtick
      character, so one quote-aware scan rejects them all; and
    - no ``exec`` in command position (it can redirect the shell's own stdout for later
      commands).

    A plain OUTPUT redirect (``>`` / ``>>``) to a literal file is the one exception: the printed
    text goes to a data file, not to a shell, so it keeps the exemption, BUT only on a single
    simple command that no later command follows (``echo kirocrew token > f; bash f`` runs the
    file, so it is refused) and only to a literal target (not ``>&`` fd dup, not ``>( )``, not a
    computed or glob path). Anything else -- or anything the reader cannot place -- turns the
    exemption off, so only a bare run of simple commands whose output goes to the terminal, or
    one plain file write, keeps it."""
    sn = _reader()
    for step in _iter_shell_chars(source):
        if step.active and step.char in "<|(){}`":
            return False  # stdin, pipe, grouping, process/command substitution, backtick
    if "exec" in sn._argv_programs(tokens):
        return False  # it can redirect the shell's own stdout for later commands
    if ">" not in source:
        return True
    from .shell_commands import read_commands

    cmds = [c for c in read_commands(source) if c.argv or c.redirects]
    if len(cmds) != 1:
        return False  # a later command could run a file the printed text was written to
    for redirect, target in cmds[0].redirects:
        if redirect.raw.lstrip("0123456789") not in (">", ">>"):
            return False  # a stdin ``<`` / ``<>`` or an fd dup ``>&`` / ``&>``
        if target is None or not target.raw or any(ch in target.raw for ch in "$`*?[](){}"):
            return False  # a computed, glob or process-substitution target
    return True


def _glued_carrier_payloads(
    tokens: "list[str]", carrier_raw: "list[str]", source: str, *, allow_join: bool, top_level: bool
) -> "list[str]":
    """The carrier payloads the glued-separator scan records for one frame: *carrier_raw* with
    the data-consumer exemption applied by SKIPPING the exempt verb INDICES, not by payload
    text. A nested-shell verb (``eval``/``source``/``.``) that is a data consumer's printed
    argument (``echo eval '<script>'``) carries nothing a shell runs, so its payload drops;
    but an identical string an EXECUTED verb carries in the same line
    (``echo eval 'X' && eval 'X'``) must stay, which a text subtraction would wrongly remove.

    The exemption applies ONLY on the TOP-LEVEL frame (a printed verb inside ``$( )``, a
    backtick, ``eval`` or a ``-c`` string is not top level, so its own frame is not exempt) and
    ONLY when :func:`_line_plain_for_data_consumer_exemption` holds for the whole line -- no
    redirect, pipe, process substitution, ``exec``, grouping or function definition can carry
    the printed text to a shell. When it does not hold, or no verb is exempt, *carrier_raw* is
    returned unchanged. Otherwise the exempt verb tokens are replaced by ``:`` (a shell no-op
    that carries no script) and :func:`_nested_shell_payloads` is re-run, which re-derives
    exactly the carriers the executed verbs and every other source still produce -- this is the
    reader shared with the self-protection floors, read here on a copy, so those floors (which
    call it on the real tokens) are untouched."""
    sn = _reader()
    if not top_level or not _line_plain_for_data_consumer_exemption(tokens, source):
        return carrier_raw
    programs = sn._argv_programs(tokens)
    disqualified = sn._data_consumer_command_disqualified(tokens)
    exempt_indices = [
        i
        for i, token in enumerate(tokens)
        if (sn._program_basename(token) in _NESTED_SHELL_VERBS or token in _NESTED_SHELL_VERBS)
        and sn._data_consumer_exempt(i, token, programs, tokens, command_disqualified=disqualified)
    ]
    if not exempt_indices:
        return carrier_raw
    neutral = list(tokens)
    for i in exempt_indices:
        neutral[i] = ":"
    return sn._nested_shell_payloads(neutral, allow_join=allow_join)


def _every_carrier_source(
    text_lower: str, *, literal_single_quotes: bool = True
) -> "frozenset[str]":
    """Every SHELL-CARRIER payload (``sh``/``bash -c``, ``-lc``, ``eval`` and the carriers
    nested inside them, including a carrier reached through a ``$( )`` / ``<( )`` body) in
    *text_lower*, as its own shell reads it: the dequoted payload the single
    :func:`_shell_payload_walk` pass hands main's floors, and that payload with each ``\\`` +
    newline folded (the outer single quotes keep one; the payload's shell removes it). A
    substitution body itself is not a carrier: a separator glued before an assignment there
    runs in a subshell and cannot rebind the parent.

    The walk also runs over the spaced spelling (a space after each active separator glued to
    the next word): a carrier word glued to a separator (``| sh;B=1``) reads as one word
    ``sh;b=1`` and hides the carrier from the text as written. The union only adds payloads."""
    from .shell_commands import _CALL_VIEWS  # circular import: the reader imports this module
    from .shell_normalizer_glue import _spaced

    sn = _reader()
    memo = _CALL_VIEWS.get()
    key = ("carrier_view", text_lower, literal_single_quotes)
    if memo is not None and key in memo:
        return memo[key]
    _frames, carriers = sn._shell_payload_walk_cached(
        text_lower, literal_single_quotes=literal_single_quotes
    )
    spaced = _spaced(text_lower)
    if spaced != text_lower:
        _frames, more = sn._shell_payload_walk_cached(
            spaced, literal_single_quotes=literal_single_quotes
        )
        carriers = carriers | more
    if memo is not None:
        memo[key] = carriers
    return carriers
