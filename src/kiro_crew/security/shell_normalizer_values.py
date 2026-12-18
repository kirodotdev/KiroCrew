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

from .shell_normalizer_walk import _VAR_USE_RE, _shell_quote_walk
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
    depth = 0
    state = 0
    ansi = False
    for token in tokens[start:]:
        walk = _shell_quote_walk(token, state=state, ansi=ansi)
        depth += walk.paren_delta
        state, ansi = walk.end_state, walk.end_ansi
        m = _SELF_NAME_RE.search(token)
        if m:
            return m.group(0)
        for verb in _KILL_BY_NAME_PROGRAMS:
            if verb in token:
                return verb
        if depth <= 0 and state == 0 and token is not tokens[start]:
            break
    return ""


# ``${VAR:0}`` / ``${VAR^^}`` / ``${VAR/x/y}`` and friends TRANSFORM a variable's own
# value.  The ``:-``/``:+``/``:=``/``:?`` default forms are deliberately NOT matched here --
# those carry a literal of their own and are handled by ``_resolve_param_defaults``.
_PARAM_TRANSFORM_RE = re.compile(r"\$\{([A-Za-z_]\w*)(?::(?![-+=?])[^}]*|[#%^,/@][^}]*)\}")


# ``${!VAR}`` expands to the value of the variable NAMED by ``VAR`` -- one more hop
# than ``${VAR}``, through the same table.
_INDIRECT_VAR_USE_RE = re.compile(r"\$\{!([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_variable_uses(token: str, values: "dict[str, str]", charge) -> str:
    """Expand ``$NAME`` / ``${NAME}`` in *token* from *values*.

    A backslash a double quote left before the use (``\\$NAME``) is kept as written, NOT
    doubled: bash removes that escape as it reads each carrier layer, so the carrier
    descent (``_shell_payload_walk`` re-tokenizing an ``eval`` / ``bash -c`` payload)
    collapses it to the bare name at the depth bash would run it, exactly as origin/main
    does. Doubling the escape held a backslash in front of the value across every descent,
    which hid a glued product name or by-name kill from the matchers at depth (``eval
    "\\$P token"`` and the nested and multi-backslash forms) -- so the escape is left for
    the descent to remove.

    Every substitution is charged to the gate call's budget (*charge*) before it is
    built: a use whose value is not tracked, or whose growth the budget refuses, stays
    as written so the gate reads and refuses it.
    """

    def expand(pattern, text: str, lookup) -> str:
        def replace(match) -> str:
            value = lookup(match)
            if value is None or not charge(len(value) - len(match.group(0))):
                return match.group(0)
            return value

        return pattern.sub(replace, text)

    token = expand(_PARAM_TRANSFORM_RE, token, lambda m: values.get(m.group(1)))
    token = expand(
        _INDIRECT_VAR_USE_RE,
        token,
        lambda m: values.get(values.get(m.group(1), "")),
    )
    return expand(_VAR_USE_RE, token, lambda m: values.get(m.group(1) or m.group(2)))
