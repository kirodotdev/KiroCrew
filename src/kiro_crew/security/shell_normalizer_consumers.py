"""Whether a token is an inert ARGUMENT of a data-consumer command.

Split out of :mod:`kiro_crew.security.shell_normalizer` to keep that file under the
2,000-line cap. This module reads only the lower lexical layer
(:mod:`shell_normalizer_walk`) and the program-name data
(:mod:`shell_normalizer_programs`); it never imports ``shell_normalizer``, which
re-exports :func:`_data_consumer_exempt` so every existing import path holds. The
whole-command half of the test (``_data_consumer_command_disqualified``) stays in
``shell_normalizer`` and its verdict is passed in as ``command_disqualified``.
"""

from __future__ import annotations

from .shell_normalizer_programs import _DATA_CONSUMER_PROGRAMS
from .shell_normalizer_walk import _CONTROL_OPERATOR_RE, _LEADING_SUBSTITUTION_RE


def _data_consumer_exempt(
    index: int,
    token: str,
    programs: "list[str]",
    tokens: "list[str]",
    *,
    command_disqualified: bool,
) -> bool:
    """True if *token* is an ARGUMENT of a command that treats arguments as data.

    ``echo <name> <verb>`` prints two words -- a mention, not an invocation.

    The exemption is refused in two cases:

    * the token carries a control operator with a NEW PROGRAM after it
      (``echo foo;kirocrew>/tmp/x``).  ``shlex`` splits on whitespace only, so such
      a token is attributed to the PRECEDING command while the part after the
      operator is a new command that really runs.  An operator at the very END of
      the token (``cp $dir/*;``) starts no program inside the token: the word before
      it is still this data consumer's argument, and the next command's words are
      the next command's -- so that token IS exempt.  (This is the one place a
      trailing operator may excuse a token: gated on the program being a data
      consumer, a quoted ``'pkill;'`` or ``'kirocrew;'`` at PROGRAM position -- a
      symlink literally named with the operator -- never reaches it.)
    * the command pipes into a shell or evaluator (``echo … | sh``), where the
      printed text is executed rather than displayed.
    * the token OPENS with a command substitution (``ls $(kirocrew update)``,
      ``cat `kirocrew token```, quotes before it notwithstanding): the token's own
      basename reading IS the body's program, so excusing the token as data would
      excuse the program that runs.  A substitution LATER in the word
      (``cp report_$(hostname)_*.log <dir>``) or inside a BRACE GROUP
      (``mv {$(date +%F),current}.log <dir>``) is a filename around a body: the
      body is judged on its own by the payload walk, which descends into every
      substitution wherever it sits, and the word itself is a filename bash never
      runs.  Refusing those made two ops routines -- archiving host-stamped or
      date-stamped logs into a product-named scratch directory -- read as a
      self-kill (each confirmed newly-refused by the scope review).

    Inheriting the exemption in any of these cases would turn a precision fix into a
    bypass.
    """
    if index <= 0:
        return False
    if any(segment for segment in _CONTROL_OPERATOR_RE.split(token)[1:]):
        return False
    if _LEADING_SUBSTITUTION_RE.match(token):
        return False
    # The command-level guards live in ``_data_consumer_command_disqualified`` and
    # their verdict arrives here already computed. Every caller iterates one fixed
    # argv, so every caller can charge them once per argv rather than once per
    # token, and the parameter is REQUIRED so that a caller cannot fall back to
    # computing them per token -- the whole-argv sweep inside them is what makes
    # that shape quadratic in the token count.
    if command_disqualified:
        return False
    return programs[index] in _DATA_CONSUMER_PROGRAMS
