"""A KAS spec grant that holds only while Crew's gate checks the spec's denies.

kiro-cli runs a command an ``allowedCommands`` entry (or an ``allowedTools`` shell
grant) covers unless a ``deniedCommands`` entry names it, and a write
``allowedPaths`` or ``allowedTools`` covers unless a ``deniedPaths`` entry does.
On KAS the projection reads any such deny as the author's restriction and asks
for every call, because a deny it carries as a KAS glob may not read the way
kiro-cli's regex does.

When Crew can read every deny itself (:mod:`kiro_crew.platform.allowed_commands`,
:mod:`kiro_crew.platform.allowed_paths`), the projection records the grants those
denies held back here, WITH the denies. The two travel as one value, so a surface
that drops it drops the grant too and the call keeps asking. The gate refuses a
call a deny names (``spec-denies`` row) and grants the rest only when the deny
check answers a clear no (``spec-builtin-grant`` row). A leaf: stdlib and the
two readers only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SpecDeniedGrant:
    """The grants a KAS session's own agent gets only after Crew checks its denies.

    *builtins* are kiro-cli built-in names (``execute_bash``, ``fs_write``),
    *commands* ``allowedCommands`` entries, *denied_commands* the spec's
    ``deniedCommands`` as written, *denied_write_paths* its write ``deniedPaths``
    anchored to absolute globs at the session's directory *cwd*.

    *web_fetch_blocked* are the spec's ``web_fetch.blocked`` entries that are plain
    URLs (``spec_denied_gate.url_literal``): a definite match refuses the fetch, any
    other hit withholds the grant. *web_fetch_blocked_complete* says whether that is
    every entry, and *web_fetch_trusted* holds the plain-URL ``web_fetch.trusted``
    entries it grants by. ``web_fetch`` in *builtins* grants a fetch no blocked
    entry reaches.

    *asked_commands* are the ``match`` globs of the spec's scoped shell ``ask`` /
    ``deny`` rules, as ``allowedCommands``-style patterns: a shell grant here holds
    only for a command none of them may match, so the rest keep prompting.
    *asked_rules* are such rules that carry an ``exclude``, as ``(match, exclude)``
    patterns: one covers a command a match pattern may match unless an exclude
    pattern matches that plain command whole.
    *kas_unmatched* is set on one request's copy only: the command KAS itself judged
    on that request and matched to no rule of its own
    (``kas_spec_denies.with_kas_verdict``); with *hook_shell_ask*, the projection
    added a PreToolUse hook's unscoped shell ``ask``, and KAS naming that one counts
    as no rule. With *asked_commands* or *asked_rules*, the shell grant holds for
    that command alone.
    """

    builtins: frozenset[str] = frozenset()
    commands: tuple[str, ...] = ()
    denied_commands: tuple[str, ...] = ()
    denied_write_paths: tuple[str, ...] = ()
    cwd: str = ""
    web_fetch_blocked: tuple[str, ...] = ()
    web_fetch_blocked_complete: bool = True
    web_fetch_trusted: tuple[str, ...] = ()
    asked_commands: tuple[str, ...] = ()
    asked_rules: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    hook_shell_ask: bool = False
    kas_unmatched: str = ""


def denies_only(value: Any) -> SpecDeniedGrant | None:
    """*value*'s denies with every grant it carries emptied, or ``None``.

    For a native sub-agent's request: the child is held to its parent's denies
    and is given none of its parent's grants.
    """
    grant = as_spec_denied_grant(value)
    if grant is None:
        return None
    return SpecDeniedGrant(
        denied_commands=grant.denied_commands,
        denied_write_paths=grant.denied_write_paths,
        cwd=grant.cwd,
        web_fetch_blocked=grant.web_fetch_blocked,
        web_fetch_blocked_complete=grant.web_fetch_blocked_complete,
    )


def as_spec_denied_grant(value: Any) -> SpecDeniedGrant | None:
    """*value* when it is a :class:`SpecDeniedGrant`, else ``None`` (no grant)."""
    return value if isinstance(value, SpecDeniedGrant) else None


@dataclass(frozen=True)
class SpecParentLimits:
    """The gate-only limits of one agent whose session started this sub-agent run.

    *agent* is that agent's name, for the refusal. The rest are its values of the
    gate's own limit fields (``ToolCall.spec_shell_allowlist``,
    ``spec_shell_readonly``, ``spec_write_allowlist``, ``spec_unjudged_denies``) and
    its deny record with every grant emptied (:func:`denies_only`). It only ever
    refuses: the gate's ``spec-parent-limits`` row judges the call under each.

    *unread_denies* are the kiro-cli tools (``execute_bash``, ``fs_write``,
    ``web_fetch``) whose deny list in that agent's spec Kiro Crew cannot read whole. Its own call of such
    a tool asks a person, so the run's does too (``spec_parent_gate.withhold_undecided``).
    """

    agent: str
    shell_allowlist: tuple[str, ...] | None = None
    shell_readonly: bool = False
    write_allowlist: tuple[str, ...] | None = None
    denies: SpecDeniedGrant | None = None
    unjudged_denies: tuple[Any, ...] = ()
    unread_denies: frozenset[str] = frozenset()


def as_parent_limits(value: Any) -> tuple[SpecParentLimits, ...]:
    """The :class:`SpecParentLimits` records in *value*; anything else is dropped."""
    if not isinstance(value, (tuple, list)):
        return ()
    return tuple(item for item in value if isinstance(item, SpecParentLimits))
