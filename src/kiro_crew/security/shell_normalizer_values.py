"""Shell text reader: the variable-value spellings the local-assignment resolver reads.

A ``$VAR`` whose value the command computes or transforms has no literal to carry
forward, so :func:`kiro_crew.security.shell_normalizer._resolve_local_assignments`
reads it through the helpers here: the protected program name a substitution could
produce, and the parameter-transform and indirect-use spellings that expand to a
tracked value. ``shell_normalizer`` reads them and re-exports every name; this module
imports only the layers below it.
"""

from __future__ import annotations

import re

from .shell_normalizer_walk import _shell_quote_walk
from .vocabulary import _KILL_BY_NAME_PROGRAMS, _SELF_NAME_RE


def _protected_name_in_substitution(tokens: "list[str]", start: int) -> str:
    """The protected program name a substitution starting at *start* could produce.

    Scans forward until the substitution closes (``shlex`` splits it across tokens
    because it splits on whitespace only) and returns the product name, or a
    by-name kill program, if either appears inside it.  Returns "" when neither does.

    The depth is read from the shared quote-aware walk, with the quote state
    carried ACROSS tokens because ``shlex`` splits on whitespace and a quoted word
    can span one. A private ``str.count`` walk closed the substitution at a QUOTED
    ``)`` and stopped scanning there, so a name hidden after it was never seen --
    an UNDER-deny for this rule, not the over-deny a previous audit of this line
    recorded.
    """
    return _protected_name_scan(tokens, start)[0]


def _protected_name_scan(tokens: "list[str]", start: int) -> "tuple[str, bool]":
    """:func:`_protected_name_in_substitution`'s name, and whether it was found only
    after an earlier token of the scan left a quote open: on DEQUOTED tokens a lone
    ``'`` from inside double quotes reads as one, so the name may sit past the
    substitution's end."""
    depth = 0
    state = 0
    ansi = False
    opened = False
    for token in tokens[start:]:
        walk = _shell_quote_walk(token, state=state, ansi=ansi)
        depth += walk.paren_delta
        m = _SELF_NAME_RE.search(token)
        if m:
            return m.group(0), opened
        for verb in _KILL_BY_NAME_PROGRAMS:
            if verb in token:
                return verb, opened
        state, ansi = walk.end_state, walk.end_ansi
        opened = opened or state != 0
        if depth <= 0 and state == 0 and token is not tokens[start]:
            break
    return "", opened


# ``${VAR:0}`` / ``${VAR^^}`` / ``${VAR/x/y}`` and friends TRANSFORM a variable's own
# value.  The ``:-``/``:+``/``:=``/``:?`` default forms are deliberately NOT matched here --
# those carry a literal of their own and are handled by ``_resolve_param_defaults``.
_PARAM_TRANSFORM_RE = re.compile(r"\$\{([A-Za-z_]\w*)(?::(?![-+=?])[^}]*|[#%^,/@][^}]*)\}")


# ``${!VAR}`` expands to the value of the variable NAMED by ``VAR`` -- one more hop
# than ``${VAR}``, through the same table.
_INDIRECT_VAR_USE_RE = re.compile(r"\$\{!([A-Za-z_][A-Za-z0-9_]*)\}")
