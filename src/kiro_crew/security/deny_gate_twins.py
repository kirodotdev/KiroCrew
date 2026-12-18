"""The spaced-twin judgement of the command deny gate.

A separator glued to a following assignment (``true;T=x;...``) hides the assignment from
main's reader. :func:`kiro_crew.security.deny_gate.is_denied` therefore calls
:func:`judged_and_audited` here, which runs :func:`_judge_with_twins`: the as-written
judgement, then the same judgement of each spaced twin, with the gate's audit rows held and
written once for the final verdict. The two refusals only this path makes,
``_NAIVE_TWIN_TOO_LONG`` and ``_GLUED_AFTER_EXPANSION``, live here; the gate re-exports them.

Every name of the gate is read through the package's ``_submodule`` resolver when called,
so a test that patches ``deny_gate`` reaches this module too.
"""

from __future__ import annotations

import re
from typing import Any

from .call_views import own_substitution_budget, substitution_budget_spent


def _submodule(name: str):  # type: ignore[no-untyped-def]
    """The package's lazy submodule seam, read when called: the gate imports this module."""
    from . import _submodule as resolve

    return resolve(name)


_NAIVE_TWIN_TOO_LONG = (
    "Blocked by security policy: this command is too long to verify its separators glued "
    "before an assignment, and it names the product or holds a $ or backtick that could "
    "compute the product command or an argument.\n"
    "Split the command into shorter commands. "
    "Refusal diagnostic: rule=credential-exfil-kirocrew-token component=glue-naive-twin-cap"
)

_GLUED_AFTER_EXPANSION = (
    "Blocked by security policy: a separator glued to the next word could not be checked "
    "with a space after it. Either a ${...} expansion holds the separator, so a space would "
    "change the expansion's text, or a ${...} comes before it that is not a plain ${NAME} "
    "(or the line's quoting cannot be read for sure) in a command that could reach the "
    "Kiro Crew CLI.\n"
    "Put a space after each separator, and keep ;, & and | out of ${...} patterns. "
    "Refusal diagnostic: rule=credential-exfil-kirocrew-token component=glue-expansion-order"
)


def _judge_with_twins(
    tool_name: str,
    extra_patterns: list[str] | None = None,
    *,
    denied_regexes: list[str] | None = None,
    reason_notes: dict[str, str] | None = None,
    waived: "frozenset[str]" = frozenset(),
    rm_floor: bool = True,
    posix_shell: bool = False,
    posix_shell_only: bool = False,
) -> str | None:
    """:func:`_is_denied_once`, plus the spaced-twin read for a glued command: a command
    whose separators are glued to the next word gets the verdict its spaced spelling
    gets, unless every computed assignment on it is strictly BENIGN. Each read after the
    first starts with a ``mark`` in the held audit, so :func:`is_denied` can tell them
    apart."""
    gate = _submodule("deny_gate")
    waiver = gate._DenyWaiver(tool_name, frozenset(waived))
    held = gate._AUDIT_HELD.get()
    verdict = gate._is_denied_once(
        tool_name,
        extra_patterns,
        denied_regexes=denied_regexes,
        reason_notes=reason_notes,
        waived=waived,
        waiver=waiver,
        rm_floor=rm_floor,
        posix_shell=posix_shell,
        posix_shell_only=posix_shell_only,
    )
    if verdict is not None or not isinstance(tool_name, str):
        return verdict
    from . import shell_normalizer_glue as glue

    if not (glue._wants_glue_frame(tool_name) or glue._wants_glue_frame(tool_name.lower())):
        return None
    base = glue._cap_text(tool_name)
    spaced = glue._spaced(base)
    if spaced == base:
        if glue._quote_walk_closes(base) and not glue._payload_is_glued(base):
            # Spacing is a no-op under the quote-aware walk. Allow as-written, EXCEPT when the
            # walk cannot be trusted to place quotes (a ``<<`` heredoc body or a ``#`` comment
            # can hold a quote the walk pairs wrongly, or an apostrophe beside a ``"`` may
            # mis-pair against a ``$(...)``/backtick) and so may hide a glued separator. Then
            # the fast-allow is withheld: under the twin-read cap the naive twin is read below;
            # over the cap it falls through to the ``_cap_could_mint`` refusal, failing closed,
            # since no twin is read past the cap and no cheap read can place a hidden separator.
            if not glue._spacing_ambiguous(base):
                return None
    if len(base) > glue._NAIVE_TWIN_MAX_CHARS:
        # A twin is read by the whole gate again; past this length that read costs
        # seconds (it outran the 25 s loop-stall watchdog at 19 KB), so no twin is read:
        # a command whose spacing could change its answer is refused (fails closed) and
        # any other keeps its as-written answer.
        work_exceeded = glue._over_cap_assignment_work_exceeded(base)
        _rules = _submodule("denied_rules")
        floors = (
            None
            if denied_regexes is None
            else frozenset(p for p in denied_regexes if p in _rules._SELF_PROTECTION_FLOOR_PATTERNS)
        )
        # These readers resolve the spelling's variables on a budget of their own: one the
        # as-written read nearly spent must not cut them short. A reading the budget did cut
        # short proves nothing, so it fails closed to the refusal below.
        with own_substitution_budget():
            keep = not work_exceeded and (
                # Trivially simple: no spacing can change its answer.
                not glue._cap_could_mint(tool_name)
                # Every glued value is a strictly benign computed substitution and no listed
                # name is shadowed, the same shortcut the under-cap path takes below.
                or (glue._quote_walk_closes(base) and glue._glued_values_all_benign(base))
                # It names no product word and has no computed command word, so it cannot
                # reach the product CLI: keep main's as-written answer for an ordinary long
                # command (a big ``curl`` or heredoc).
                or not glue._over_cap_could_reach_product(base, floors)
            )
            cut_short = substitution_budget_spent()
        if keep and not cut_short:
            return None
        mint = _rules._SELF_PROTECTION_FLOOR_BY_ID["credential-exfil-kirocrew-token"]
        # The rule's effective set, as _is_denied_once reads it: an operator who
        # disabled the mint rule has disabled this refusal too. Never waived.
        if denied_regexes is None:
            denied_regexes = _rules.catalog_effective_denied()
        if mint not in denied_regexes:
            return None
        if held is not None:
            held.append(("mark", ()))
        gate._emit_deny_event(tool_name, mint, tool_name)
        return _NAIVE_TWIN_TOO_LONG
    # When every glued assignment is trapped in a child scope no command reads, a twin refusal
    # for the credential-mint rule is only main's own scope-blind false positive and is dropped
    # below. This is rule-scoped, not a twin skip: the twin is still read, so a self-protection
    # floor (ssh-self, git/tar-self, kill) that the spaced spelling would trip is still enforced.
    mint_is_child_scoped = glue._glue_scope_allows_as_written(base)
    # A carrier the spaced twin exposes (``true;S=bash; $S -c '<glued>'`` binds ``S`` only once
    # spaced) carries its glued payload into the twin unspaced, so the naive twin is read too.
    needs_naive = (
        not glue._quote_walk_closes(base)
        or glue._payload_is_glued(base)
        or glue._spacing_ambiguous(base)
        or (spaced != base and glue._payload_is_glued(spaced))
    )
    twins = [spaced] if spaced != base else []
    if needs_naive:
        naive = glue._naively_spaced(base)
        if naive != base and naive not in twins:
            twins.append(naive)
    if glue._EXPANSION_OPENER.search(glue._fold_line_continuations(base)):
        # After a ``${...}`` main's reader keeps a left-glued ``&&`` in the word before it, so
        # the spaced twin with a space on both sides of ``&&`` is read too.
        both = glue._and_spaced(spaced)
        if both != base and both not in twins:
            twins.append(both)
    if glue._quote_walk_closes(base) and glue._glued_values_all_benign(base):
        # Every assignment glued to a separator is a benign computed value, so the twin
        # read would find no mint the as-written pass missed; keep its ALLOW verdict.
        return None
    for twin in twins:
        if held is not None:
            held.append(("mark", ()))
        with own_substitution_budget():  # each read is bounded on its own spend (Opus 5.5)
            verdict = gate._is_denied_once(
                twin,
                extra_patterns,
                denied_regexes=denied_regexes,
                reason_notes=reason_notes,
                waived=waived,
                waiver=waiver,
                rm_floor=rm_floor,
                posix_shell=posix_shell,
                posix_shell_only=posix_shell_only,
            )
            if verdict is not None and mint_is_child_scoped and _refused_by_mint(verdict):
                # A child-scoped binding: main's scope-blind mint refusal, not ours. Only that
                # rule is dropped: the same twin is judged again without it, so every other
                # rule still reads this spelling. It shares the twin's budget, so a
                # reading that budget cut short is refused, not reused.
                _rules = _submodule("denied_rules")
                effective = (
                    _rules.catalog_effective_denied() if denied_regexes is None else denied_regexes
                )
                mint = _mint_pattern()
                rest = [p for p in effective if p != mint]
                shipped = getattr(effective, "shipped", None)
                if shipped is not None:  # keep which rows are shipped: their narrowings read it
                    rest = _rules.EffectiveDenied(rest, shipped - {mint})
                if held is not None:
                    held.append(("mark", ()))
                verdict = gate._is_denied_once(
                    twin,
                    extra_patterns,
                    denied_regexes=rest,
                    reason_notes=reason_notes,
                    waived=waived,
                    waiver=waiver,
                    rm_floor=rm_floor,
                    posix_shell=posix_shell,
                    posix_shell_only=posix_shell_only,
                )
        if verdict is not None:
            return _twin_refusal_for(tool_name, verdict)
    _floor_rules = _submodule("denied_rules")
    under_cap_floors = (
        None
        if denied_regexes is None
        else frozenset(
            p for p in denied_regexes if p in _floor_rules._SELF_PROTECTION_FLOOR_PATTERNS
        )
    )
    with own_substitution_budget():  # its reach check reads on a budget of its own, as above
        expansion_refuses = glue._expansion_before_glued_separator(
            base, quote_blind=needs_naive, floor_enabled=under_cap_floors
        )
        expansion_refuses = expansion_refuses or substitution_budget_spent()
    if expansion_refuses:
        # A separator inside a ``${...}`` is pattern text that the twins space, so their
        # allow does not show the spaced spelling's answer: fail closed.
        _rules = _submodule("denied_rules")
        mint = _rules._SELF_PROTECTION_FLOOR_BY_ID["credential-exfil-kirocrew-token"]
        if denied_regexes is None:
            denied_regexes = _rules.catalog_effective_denied()
        if mint in denied_regexes:
            if held is not None:
                held.append(("mark", ()))
            gate._emit_deny_event(tool_name, mint, tool_name)
            return _GLUED_AFTER_EXPANSION
    return None


def _mint_pattern() -> str:
    """The credential-mint floor rule's pattern, the key its refusal names."""
    rules = _submodule("denied_rules")
    return rules._SELF_PROTECTION_FLOOR_BY_ID["credential-exfil-kirocrew-token"]  # type: ignore[no-any-return]


def _refused_by_mint(verdict: str) -> bool:
    """Whether *verdict* is the credential-mint rule's own refusal, read from the key its
    first line names (never from note text, which an operator rule can set)."""
    return bool(_submodule("deny_waiver").deny_reason_key(verdict) == _mint_pattern())


_TWIN_DIAGNOSTIC_RE = re.compile(r"^Refusal diagnostic: rule=(\S+) component=(\S+) span=.*$", re.M)


def _twin_refusal_for(tool_name: str, verdict: str) -> str:
    """*verdict*, a refusal a spaced-twin read made, with its diagnostic line rebuilt for the
    command as submitted. The twin holds spaces the submitted command does not, so the span and
    character census the floor took from it point at offsets *tool_name* does not have; the
    line names the whole submitted command instead (Opus 5.5)."""
    _diag = _submodule("diagnostics")
    return _TWIN_DIAGNOSTIC_RE.sub(
        lambda found: _diag.refusal_diagnostic(found[1], found[2], tool_name).as_line(), verdict
    )


def judged_and_audited(
    tool_name: str,
    extra_patterns: "list[str] | None" = None,
    *,
    denied_regexes: "list[str] | None" = None,
    reason_notes: "dict[str, str] | None" = None,
    waived: "frozenset[str]" = frozenset(),
    rm_floor: bool = True,
    posix_shell: bool = False,
    posix_shell_only: bool = False,
) -> "str | None":
    """:func:`_judge_with_twins`, with its SEL audit written for the final verdict only,
    against the command as submitted (never a twin's text). A refusal a twin read made
    records one deny event and no exception row: the exceptions an earlier read granted
    did not allow the command. Any other verdict records the as-written read's rows as
    that read made them and, on an allow, each exception only a twin read granted, once,
    with the ``push_allowed`` at most once. An exception row that cannot be written
    turns the allow into that rule's refusal."""
    gate = _submodule("deny_gate")
    kwargs: "dict[str, Any]" = dict(
        denied_regexes=denied_regexes,
        reason_notes=reason_notes,
        waived=waived,
        rm_floor=rm_floor,
        posix_shell=posix_shell,
        posix_shell_only=posix_shell_only,
    )
    if gate._AUDIT_HELD.get() is not None:  # a nested judgement: the outer one writes
        return gate._judge_with_twins(tool_name, extra_patterns, **kwargs)  # type: ignore[no-any-return]
    held: "list[tuple[str, tuple[Any, ...]]]" = []
    token = gate._AUDIT_HELD.set(held)
    try:
        verdict = gate._judge_with_twins(tool_name, extra_patterns, **kwargs)
    finally:
        gate._AUDIT_HELD.reset(token)
    reads: "list[list[tuple[str, tuple[Any, ...]]]]" = [[]]
    for kind, args in held:
        if kind == "mark":
            reads.append([])
        else:
            reads[-1].append((kind, args))
    if verdict is not None and len(reads) > 1:
        deny = next((args for kind, args in reads[-1] if kind == "deny"), None)
        if deny is not None:
            gate._emit_deny_event(tool_name, deny[1], tool_name, rule=deny[4], component=deny[5])
        return verdict  # type: ignore[no-any-return]
    refused = verdict is not None
    granted: "set[tuple[Any, ...]]" = set()
    for index, read in enumerate(reads):
        for kind, args in read:
            if kind == "deny" and refused:
                *row, rule, component = args
                gate._emit_deny_event(*row, rule=rule, component=component)
            elif kind == "exception" and not (index and args in granted):
                granted.add(args)
                pattern, mechanism, extra, critical = args
                written = gate._emit_deny_exception_event(
                    tool_name, pattern, mechanism, extra=dict(extra) or None, critical=critical
                )
                if not written and not refused:
                    gate._emit_deny_event(tool_name, pattern, tool_name)
                    return _submodule("denied_rules")._deny_reason(  # type: ignore[no-any-return]
                        pattern, reason_notes
                    )
    # A push an allowed command makes may be recognised only by a twin read (it exposed a
    # glued separator the as-written read ran past), so scan EVERY read, not just the
    # first. Emit one audit, attributed to the submitted command text.
    # A push the git-publish floor let through on a waiver (it held a ``publish_waived``
    # row) is recorded by that waiver's exception row, not as a branch-gate allow.
    waived_push = any(kind == "publish_waived" for read in reads for kind, _a in read)
    if (
        not refused
        and not waived_push
        and any(kind == "push" for read in reads for kind, _a in read)
    ):
        gate._schedule_push_allow_audit(tool_name)
    return verdict  # type: ignore[no-any-return]
