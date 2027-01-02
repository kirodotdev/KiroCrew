"""The built-in denied-command catalog, its linear matcher and the evaluator seam.

The default catalog is configurable: its rows are DEFAULT-OFF, turned on by the
owner from the security settings surface, and force-pinnable by a governance policy.
Separate pin-only compatibility rows are enforced and displayed only when pinned.
That makes it the opposite of the keystone in ``paths`` -- a row here can be
turned off, so nothing that must always hold may live here alone.

Three things in this module are load bearing beyond their own tier.

The floor id sets and pattern tables are DERIVED from catalog categories rather
than hand-maintained, so a new row in a floor-enforced category is covered
automatically and the pattern set and id set cannot drift apart. They are read
by the argv-structural floor, which owns no catalog knowledge of its own.

The matcher exists because the rule patterns were authored for a linear-time
(RE2-style) engine and are not safe to hand to a backtracking engine verbatim.
It is an EVALUATION-layer rewrite only: the catalog rows, and the golden fixture
the parity test pins to, stay byte-for-byte what they were, and a refusal still
reports the original pattern.

The refusal producer is the single place refusal text is formed. Its first line
is frozen because two consumers parse it, one of them with a per-line
end-anchored regex; an operator note therefore goes on a second line, which both
consumers ignore.

The catalog and the tables derived from it live in owner modules beside this
one, and this module is the import path of every name they define:
``denied_rules_catalog`` holds the row type and the built-in rows, and
``denied_rules_tables`` the lookups by id and by pattern, the floor rule id
sets with their notes, and the flat pattern list. The pin resolvers, the
effective-list resolver, the exception surface, the matcher, the refusal
producer and the environment tier stay here. A read through this module
answers with the owner's object, and a write reaches every owner that binds
the name (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import fnmatch
import importlib as _importlib
import logging
import re
import sys as _sys
from typing import TYPE_CHECKING

from .denied_rules_catalog import BUILTIN_DENIED_RULES, PIN_ONLY_DENIED_RULES, DeniedCommandRule
from .denied_rules_tables import (  # noqa: F401
    _ENV_CRED_SHARED_RULE_IDS,
    _GIT_PUBLISH_FLOOR_BY_ID,
    _GIT_PUBLISH_FLOOR_NOTES,
    _GIT_PUBLISH_RULE_PATTERNS,
    _GIT_PUBLISH_UNGATED,
    _GRANTS_ARGV_PATTERN,
    _INTERPRETER_RULE_PATTERNS,
    _LITERAL_CONCAT_RE,
    _RULE_ID_BY_PATTERN,
    _RULES_BY_ID,
    _SELF_PROTECTION_FLOOR_BY_ID,
    _SELF_PROTECTION_FLOOR_NOTES,
    _SELF_PROTECTION_FLOOR_PATTERNS,
    BUILTIN_DENY_PATTERNS,
    _grants_argv_hit,
)
from .diagnostics import RefusalDiagnostic, annotate_refusal, refusal_diagnostic
from .shell_normalizer import _SHELL_ACTIVE_CHARS

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)


# ── Governance pins ("commands"-scope ceiling and profile pins) ──
# Prior spellings of rules whose patterns were later rewritten.  A governance
# policy persists the pattern STRING it pinned, and the pin resolvers treat a
# pattern as pinning a built-in rule only when it maps back to a rule id — so a
# ceiling or profile written against an older catalog must keep resolving to
# the rule id after an upgrade (upgrade monotonicity), or a stale pin falls out
# of the id map and a user opt-out drops a rule the administrator pinned.
# LOOKUP-ONLY: consulted by :func:`_rule_id_for_pattern` (the pin resolvers),
# never merged into ``_RULE_ID_BY_PATTERN`` — the legacy spellings must not
# count as built-ins for ``_DenyMatcher``'s fast-path election or SEL
# enrichment, and they never enter ``BUILTIN_DENY_PATTERNS`` or the golden
# manifest.
#
# Only a row that still EXISTS may have an alias here.  The pre-widening
# spellings of the ``restart`` / ``update`` / ``cloud`` / ``gateway restart``
# rows are deliberately absent: those rows do not exist, their enforcement is
# the ungated argv floor (``_SELF_PROTECTION_UNGATED_FLOOR_IDS``), which no
# opt-out can reach, so there is nothing left for such a pin to force back on.
# A persisted pin in either of those spellings resolves to ``None`` and is
# reported by ``_resolved_pin_ids`` as pinning nothing -- which is the truth,
# and preferable to resolving it onto an id the catalog cannot display or
# toggle.
_LEGACY_RULE_ID_BY_PATTERN: dict[str, str] = {
    # The bare-substring spelling of ``reverse-shell-nc`` that a policy written
    # against an older catalog pins; the row itself is anchored to the command
    # token (``_NETCAT_EXEC_PATTERN``) and stays force-pinnable under that pin.
    "nc -e.*": "reverse-shell-nc",
    # Prior spellings of the three ``pipe-to-shell`` rows, without the ``\b`` after the
    # shell's name; a policy written against an older catalog pins them.
    "curl .* \\| bash": "pipe-to-shell-curl-bash",
    "curl .* \\| sh": "pipe-to-shell-curl-sh",
    "wget .* \\| bash": "pipe-to-shell-wget-bash",
    # Prior spellings of the two interpreter-payload rows, with ``(?:\w+\.)?`` before
    # their call names; a policy written against an older catalog pins them.
    (
        "(?:['\"][\\w.:/\\\\-]*kiro[-.]?crew[\\w.]*['\"]"
        "[\\s,\\[\\]\\(\\)+*'\"=\\w-]*['\"]token['\"]"
        "|(?:os\\.system|os\\.popen|os\\.exec\\w*|(?:asyncio\\.)?create_subprocess_\\w*"
        "|(?:\\w+\\.)?(?:run|call|check_call|check_output|popen|Popen|getoutput|getstatusoutput)"
        "|commands\\.getoutput|popen\\d?|system|shell_exec|passthru|proc_open"
        "|child_process\\.exec\\w*|exec\\w*sync|spawn\\w*|kernel\\.system|io\\.popen)"
        "\\s*\\(?\\s*[a-z]{0,2}['\"][^'\"]*\\b(?:kiro[-.]?crew|irocrew)\\b[^'\"]*\\btoken\\b)"
    ): "credential-exfil-kirocrew-token-argv",
    (
        "(?:(?:os\\.system|os\\.popen|os\\.exec\\w*|(?:asyncio\\.)?create_subprocess_\\w*"
        "|(?:\\w+\\.)?(?:run|call|check_call|check_output|popen|Popen|getoutput|getstatusoutput)"
        "|commands\\.getoutput|popen\\d?|system|shell_exec|passthru|proc_open"
        "|child_process\\.exec\\w*|exec\\w*sync|spawn\\w*|kernel\\.system|io\\.popen)"
        "(?:\\s*\\(?\\s*[a-z]{0,2}['\"][^'\"]*\\b(?:pkill|killall)\\b"
        "[^'\"]*\\b(?:kiro[-.]?crew|irocrew)\\b"
        "|[\\s\\(\\[]*['\"][\\w.:/\\\\-]*(?:pkill|killall)['\"]"
        "[\\s,\\[\\]\\(\\)+*'\"=\\w-]*['\"][^'\"]*(?:kiro[-.]?crew|irocrew))"
        "|(?:os\\.kill(?:pg)?|process\\.kill|\\bkillpg)\\s*\\([^)]*irocrew)"
    ): "self-protection-kill-interpreter",
    # Prior spellings of the same two rows, with an open ``\w*`` tail after
    # ``spawn``, ``exec`` and ``create_subprocess_``.
    (
        "(?:['\"][\\w.:/\\\\-]*kiro[-.]?crew[\\w.]*['\"]"
        "[\\s,\\[\\]\\(\\)+*'\"=\\w-]*['\"]token['\"]"
        "|(?:os\\.system|os\\.popen|os\\.exec\\w*|(?:asyncio\\.)?create_subprocess_\\w*"
        "|(?:run|call|check_call|check_output|popen|Popen|getoutput|getstatusoutput)"
        "|commands\\.getoutput|popen\\d?|system|shell_exec|passthru|proc_open"
        "|child_process\\.exec\\w*|exec\\w*sync|spawn\\w*|kernel\\.system|io\\.popen)"
        "\\s*\\(?\\s*[a-z]{0,2}['\"][^'\"]*\\b(?:kiro[-.]?crew|irocrew)\\b[^'\"]*\\btoken\\b)"
    ): "credential-exfil-kirocrew-token-argv",
    (
        "(?:(?:os\\.system|os\\.popen|os\\.exec\\w*|(?:asyncio\\.)?create_subprocess_\\w*"
        "|(?:run|call|check_call|check_output|popen|Popen|getoutput|getstatusoutput)"
        "|commands\\.getoutput|popen\\d?|system|shell_exec|passthru|proc_open"
        "|child_process\\.exec\\w*|exec\\w*sync|spawn\\w*|kernel\\.system|io\\.popen)"
        "(?:\\s*\\(?\\s*[a-z]{0,2}['\"][^'\"]*\\b(?:pkill|killall)\\b"
        "[^'\"]*\\b(?:kiro[-.]?crew|irocrew)\\b"
        "|[\\s\\(\\[]*['\"][\\w.:/\\\\-]*(?:pkill|killall)['\"]"
        "[\\s,\\[\\]\\(\\)+*'\"=\\w-]*['\"][^'\"]*(?:kiro[-.]?crew|irocrew))"
        "|(?:os\\.kill(?:pg)?|process\\.kill|\\bkillpg)\\s*\\([^)]*irocrew)"
    ): "self-protection-kill-interpreter",
}


def _rule_id_for_pattern(pattern: str) -> "str | None":
    """Resolve a governance-pinned pattern string to a built-in rule id.

    Current catalog spellings first, then the legacy (pre-widening) spellings,
    so a persisted policy keeps its pin across a pattern change.
    """
    return _RULE_ID_BY_PATTERN.get(pattern) or _LEGACY_RULE_ID_BY_PATTERN.get(pattern)


def _resolved_pin_ids(pins: "Iterable[str]", component: str) -> set[str]:
    """Rule ids for *pins*, naming every pin that resolves to none.

    A pin that maps to no rule id used to leave in a set comprehension's filter,
    which is the same defect a refusal naming no rule has, one layer up: an
    administrator writes a ceiling, the pin silently pins nothing, and the policy
    still reads as valid everywhere it is displayed. So an unresolvable pin is
    reported -- by SHAPE, through the same diagnostic record a refusal carries,
    because a persisted pin is a PATTERN an operator authored and a log line
    quoting it would put a policy body into the log for every failed lookup.
    ``rule`` therefore names the failure, not the pin, and the shape is what tells
    an administrator which of their entries it was.

    Reporting only -- the resolved set is exactly what the comprehension produced,
    so no pin becomes more or less enforced by being named. Widening resolution
    itself (a trimmed form, an id-shaped pin resolved directly) is the governance
    cluster's own change and is deliberately not done here.
    """
    resolved: set[str] = set()
    for pin in pins:
        rule_id = _rule_id_for_pattern(pin)
        if rule_id is None:
            logger.warning(
                "governance pin resolves to no built-in rule and pins nothing; %s",
                refusal_diagnostic("governance-pin-unresolved", component, pin).as_line(),
            )
            continue
        resolved.add(rule_id)
    return resolved


def pinned_builtin_command_ids() -> set[str]:
    """Return built-in rule ids force-pinned by the ACTIVE governance ceiling.

    A governance ``commands``-scope deny policy can pin a built-in rule as
    un-opt-out-able.  A pattern is treated as pinning a built-in rule when it is
    string-identical to that rule's regex.

    Scope: the **active** Level-1 ceiling (``current_context().governance``)
    ONLY.  This is the ENFORCEMENT accessor (the hooks gate force-re-adds these
    ids so a user opt-out cannot weaken a ceiling pin, tightest-wins).  It does
    NOT union other profiles' pins — a rule pinned only for profile A must not be
    force-enforced for profile B or a no-profile session (that would break
    profile-scoped governance).  Per-profile command enforcement is handled
    separately by the gate's ``_governance_denial`` commands-scope deny plane,
    which resolves the *bound* profile.  For the surface-agnostic Settings
    snapshot (which must over-lock across all profiles) use
    :func:`pinned_builtin_command_ids_for_snapshot`.

    Fail-soft: returns an empty set on a standalone/ungoverned host or if
    governance resolution fails (mirrors the degrade discipline elsewhere in this
    module; ``PlatformCompositionError`` still propagates fail-closed).
    """
    from kiro_crew.platform import governance as _governance
    from kiro_crew.platform.context import PlatformCompositionError, current_context

    try:
        ceiling = current_context().governance
        if ceiling is None:
            return set()
        # ``resolve_pinned_commands`` is provided by the governance module (a
        # sibling change-set); resolve it dynamically so this module composes
        # regardless of build order.  Missing symbol → no pins (fail-soft).
        resolver = getattr(_governance, "resolve_pinned_commands", None)
        if resolver is None:
            return set()
        pins = resolver(ceiling)
        return _resolved_pin_ids(pins, "commands-ceiling-pin")
    except PlatformCompositionError:
        raise
    except Exception:
        return set()


def unloadable_profile_pin_ids() -> set[str]:
    """Every pin-only row id while a governance profile could not be loaded.

    Such a profile may pin those rows, and a lost bind leaves no surface to
    enforce them, so they are refused everywhere until it loads. Empty otherwise;
    an error fails closed.
    """
    try:
        from kiro_crew.platform.governance_profiles import profile_load_failed

        failed = profile_load_failed()
    except Exception:
        failed = True
    return {rule.id for rule in PIN_ONLY_DENIED_RULES} if failed else set()


def pinned_builtin_command_ids_for_snapshot() -> set[str]:
    """Built-in rule ids pinned by the ceiling OR by ANY loaded profile.

    DISPLAY accessor for the surface-agnostic Settings > Security snapshot, which
    has no session/agent/app to resolve a single *active* profile.  It unions the
    active ceiling pins (:func:`pinned_builtin_command_ids`) with the pins from
    ALL loaded profiles, so a rule pinned by ANY profile renders locked and is
    never presented as freely disableable — otherwise a profile-pinned rule would
    surface as a no-op opt-out (UI reports success, but the bound-profile gate
    still denies).  Conservative by design (over-locks, never under-locks).

    This is DISPLAY-only: the ENFORCEMENT gate uses the ctx-scoped
    :func:`pinned_builtin_command_ids` (active ceiling) + the bound-profile deny
    plane, so unioning all profiles here does NOT widen enforcement.

    Fail-soft like :func:`pinned_builtin_command_ids`.
    """
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        ids = pinned_builtin_command_ids()
    except PlatformCompositionError:
        raise
    except Exception:
        ids = set()
    try:
        from kiro_crew.platform.governance_profiles import all_profile_pinned_commands

        ids |= _resolved_pin_ids(all_profile_pinned_commands(), "profile-pin")
    except Exception:
        pass
    return ids | unloadable_profile_pin_ids()


class EffectiveDenied(list[str]):
    """The effective regex-tier deny list, plus which entries are shipped.

    ``shipped`` holds the patterns present only because a shipped rule is enabled
    or pinned, never one the operator also authored. Pattern text is not
    provenance: an operator rule typed identical to a shipped one gets no
    shipped-only narrowing. A plain list records nothing, so it narrows nothing.
    """

    def __init__(self, patterns: "Iterable[str]", shipped: "Iterable[str]") -> None:
        super().__init__(patterns)
        self.shipped: frozenset[str] = frozenset(shipped)


def owner_enabled_rule_ids(
    enabled_ids: "Iterable[str]", disabled_ids: "Iterable[str]", disable_all: bool
) -> frozenset[str]:
    """The rule ids the owner turned on: in ``enabled_ids``, not in ``disabled_ids``.

    Empty while ``disable_all`` is set. Governance pins and the floors are not part
    of it; :func:`compute_effective_denied` adds the pins.
    """
    if disable_all:
        return frozenset()
    return frozenset(enabled_ids) - frozenset(disabled_ids)


def compute_effective_denied(
    rules: "list[DeniedCommandRule]",
    disabled_ids: "Iterable[str]",
    disable_all: bool,
    user_added: "Iterable[str]",
    governance_pins: "Iterable[str]",
    *,
    enabled_ids: "Iterable[str] | None" = None,
) -> list[str]:
    """Resolve the effective regex-tier deny list (pure, deterministic).

    Returns the ordered, de-duplicated list of REGEX strings to enforce:

    1. For each rule in ``rules`` (input order), include ``rule.pattern`` if
       ``rule.id`` is on (:func:`owner_enabled_rule_ids`: in ``enabled_ids``, not
       in ``disabled_ids``, and ``disable_all`` false) or ``rule.id in
       governance_pins``. A governance pin adds a rule even when the owner left it
       off, disabled it or set disable-all (tightest-wins): an enterprise pin
       cannot be opted out.

       ``enabled_ids`` is the owner's opt-in list. Every built-in rule ships off,
       so a caller that resolves keystone state passes that list, empty when the
       owner turned nothing on (``resolve_effective_denied_regexes``,
       :func:`default_effective_denied`, computer-use typed text). ``None`` is the
       arithmetic over the rule list the caller chose itself, every rule in
       ``rules`` taken as turned on: what :func:`catalog_effective_denied` and a
       test of one row use.
    2. Include a pin-only compatibility row when its id is in ``governance_pins``
       or the owner turned it on (in ``enabled_ids``, under the same
       ``disabled_ids`` / ``disable_all`` rule as step 1). Settings lists such a
       row while a governance profile pins it, so an owner's opt-in there must
       hold in every session, not only in sessions bound to that profile. A
       pin-only row nobody pinned or turned on stays off; with ``enabled_ids``
       ``None`` only the ids in ``rules`` count as turned on, so none is added.
    3. Append every entry of ``user_added`` verbatim (the user's own regexes).
    4. De-duplicate preserving first-seen order.

    The result is an :class:`EffectiveDenied` recording which entries came only
    from steps 1 and 2, so a caller that passes it on passes their provenance too.

    No I/O, no config reads, no globals mutated: callers (the hooks gate) own
    where ``enabled_ids`` / ``disabled_ids`` / ``disable_all`` / ``user_added`` /
    ``governance_pins`` come from.
    """
    on = owner_enabled_rule_ids(
        [r.id for r in rules] if enabled_ids is None else enabled_ids, disabled_ids, disable_all
    )
    pins = set(governance_pins)
    shipped: list[str] = []
    for rule in rules:
        if rule.id in on or rule.id in pins:
            shipped.append(rule.pattern)
    shipped.extend(
        rule.pattern for rule in PIN_ONLY_DENIED_RULES if rule.id in pins or rule.id in on
    )
    authored = list(user_added)
    own = set(authored)
    return EffectiveDenied(dict.fromkeys(shipped + authored), (p for p in shipped if p not in own))


def _pins_in_force() -> set[str]:
    """The active ceiling's pins plus every pin-only row while a profile failed to load.

    A pin failure resolves to no ceiling pins, never to an error.
    """
    try:
        pins = pinned_builtin_command_ids()
    except Exception:
        pins = set()
    return pins | unloadable_profile_pin_ids()


def default_effective_denied(*, enabled_ids: "Iterable[str]" = ()) -> list[str]:
    """The set for a caller with no keystone state: the pinned rows only.

    Every built-in row ships off, so the default is the rows the active ceiling pins
    (an in-memory read) plus every pin-only row while a profile could not be loaded
    (``unloadable_profile_pin_ids``, which re-stats the profiles dir only off the
    event loop). *enabled_ids* adds rows an owner turned on when the caller has
    read them. A pin failure keeps that set: it never drops a row the owner
    turned on, and never turns a row on that the owner did not.
    """
    return compute_effective_denied(
        BUILTIN_DENIED_RULES, (), False, (), _pins_in_force(), enabled_ids=enabled_ids
    )


def catalog_effective_denied() -> list[str]:
    """Every default catalog row plus the pins in force.

    What :func:`is_denied` judges against when its caller passes no set, which makes
    it the catalog's own reading of a command: whether ANY shipped row matches it.
    No gate that enforces a command passes no set; each passes the effective set
    its keystone state resolves to (built-ins off unless turned on), or
    :func:`default_effective_denied` when it has none.
    """
    return compute_effective_denied(BUILTIN_DENIED_RULES, (), False, (), _pins_in_force())


def enabled_rule_ids(denied_regexes: "list[str] | None") -> "frozenset[str] | None":
    """Resolve an effective REGEX list to the set of enabled built-in rule ids.

    The always-on gates (``audit_bash_exfiltration``, ``_check_imds_access``,
    ``is_sensitive_path_for_agent``) are keyed by rule id, while the hooks gate
    holds the effective set as patterns. This is the one translation, done once
    per tool call.

    ``None`` in, ``None`` out — and ``None`` means "all enabled" to every consumer
    (the catalog's own reading, as ``is_denied`` with no set). A gate that enforces
    a command passes its resolved set, never ``None``. A pattern with no catalog
    id (a user-added regex) contributes nothing, which is correct: those rules have
    no always-on branch to gate.
    """
    if denied_regexes is None:
        return None
    ids = {_RULE_ID_BY_PATTERN.get(p) for p in denied_regexes}
    return frozenset(rid for rid in ids if rid is not None)


def builtin_denied_rules(governance_pins: "Iterable[str]" = ()) -> list[dict]:
    """Serialize default rows plus compatibility rows named by explicit pin ids.

    Each entry has exactly ``{id, pattern, category, description}``. This is
    pure: callers resolve ceiling/profile pins off the event loop and pass them
    explicitly. Without pins, only the default rows are returned (each ships off;
    the snapshot says which are on).
    """
    pins = set(governance_pins)
    visible = [*BUILTIN_DENIED_RULES, *(r for r in PIN_ONLY_DENIED_RULES if r.id in pins)]
    return [
        {
            "id": r.id,
            "pattern": r.pattern,
            "category": r.category,
            "description": r.description,
        }
        for r in visible
    ]


def edition_denied_rules() -> list[DeniedCommandRule]:
    """Denied-command rules contributed by the composed edition, validated.

    Reads ``current_context().denied_rules.denied_rules()`` (the
    ``DeniedRuleProvider`` seam) and returns only entries safe to union into the
    TOGGLEABLE regex tier.  Unlike the ``SecurityOverlay`` floor these rules are
    the owner's to turn on and off — the whole point of the seam — so they are
    resolved by ``compute_effective_denied`` exactly like a built-in: off until
    ``enabled_ids`` names them, and ``disabled_ids`` / ``disable_all`` still win.

    Rejected (skipped with a warning, never raised):

    * a non-:class:`DeniedCommandRule` entry, or one with a blank ``id`` /
      ``pattern`` — there would be nothing to key an opt-out on;
    * an ``id`` colliding with a BUILT-IN rule id — ``enabled_ids`` is one flat
      set, so a collision would make one rule's toggle silently move the other.
      The built-in wins, mirroring the ADD-only de-dupe the skill-discovery seam
      uses for provider names;
    * a duplicate ``id`` within the edition's own list (first occurrence wins).

    A kept entry's ``note`` is carried through as text. It is not checked here,
    because it never takes part in matching; :mod:`kiro_crew.deny_guidance`, which
    renders it, drops a note it cannot show safely.

    Fail-soft: an ungoverned/standalone host, a provider that does not implement the
    protocol, or one that raises all yield ``[]`` — the built-in catalog stands on
    its own and the un-weakenable overlay floor is untouched either way, so
    degrading here loses only an additive rule.  ``PlatformCompositionError``
    still propagates fail-closed, as everywhere else in this module.
    """
    # Function-local by necessity, not style: importing ``kiro_crew.platform.context``
    # at module scope executes ``kiro_crew.platform.__init__``, which imports
    # ``platform.security_authority``, which imports THIS module — a genuine cycle.
    # The pre-existing local import in ``installed_context``'s caller below has the
    # same cause. (``top-level-imports``, documented exception.)
    from kiro_crew.platform.context import PlatformCompositionError, current_context

    try:
        ctx = current_context()
        contributed = list(ctx.denied_rules.denied_rules())
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("edition denied_rules lookup failed; using built-ins only", exc_info=True)
        return []

    out: list[DeniedCommandRule] = []
    seen: set[str] = set()
    for rule in contributed:
        rid = getattr(rule, "id", None)
        pattern = getattr(rule, "pattern", None)
        if not isinstance(rid, str) or not rid.strip():
            logger.warning("edition denied rule with no id skipped")
            continue
        if not isinstance(pattern, str) or not pattern.strip():
            logger.warning("edition denied rule %s has no pattern; skipped", rid)
            continue
        if rid in _RULES_BY_ID:
            logger.warning(
                "edition denied rule %s collides with a built-in rule id; built-in wins", rid
            )
            continue
        if rid in seen:
            logger.warning("edition denied rule %s is a duplicate; first occurrence wins", rid)
            continue
        if not is_safe_user_regex(pattern):
            # The matcher DISABLES a malformed or ReDoS-prone pattern and only logs
            # (see ``_DeniedMatcher.__init__``). Publishing it anyway would put a
            # row in Settings → Security that reads enabled and toggles cleanly
            # while matching nothing — a control that looks present and is not,
            # which is the exact failure this seam exists to remove. Skip it so the
            # panel's enabled set and the matcher's cannot disagree.
            logger.warning(
                "edition denied rule %s has an unsafe or malformed pattern; skipped", rid
            )
            continue
        if not _matches_full_input(pattern):
            # The matcher would route this one to the length-bounded window (see
            # ``_DENY_FALLBACK_SCAN_MAX_CHARS``), so padding the command past the
            # cap defeats it. Same reasoning as the check above: a rule that scans
            # only a prefix is bypassable, and publishing it as enforcing would
            # make the panel claim a guarantee the matcher does not give. An
            # edition wanting this pattern writes fixed text before each top-level
            # ``.*``, or a bounded gap such as ``[^;&|\n]*`` (one fragment), or uses
            # the un-weakenable overlay if it truly needs the loose form.
            logger.warning(
                "edition denied rule %s would only scan the first %d chars; skipped",
                rid,
                _DENY_FALLBACK_SCAN_MAX_CHARS,
            )
            continue
        seen.add(rid)
        out.append(
            DeniedCommandRule(
                id=rid,
                pattern=pattern,
                category=str(getattr(rule, "category", "") or "edition"),
                description=str(getattr(rule, "description", "") or ""),
                note=str(getattr(rule, "note", "") or ""),
            )
        )
    return out


# Exceptions keyed by the deny pattern they apply to. If an input matches
# a deny pattern AND one of that pattern's exceptions, the deny is skipped.
# This avoids a blanket allowlist that could bypass unrelated deny rules.
# Exceptions are NOT applied when the input contains command separators
# (;, &&, ||, |, newlines) to prevent chaining bypasses.
#
# Scoped carve-out for INERT MENTIONS of a destructive literal.
#
# A read-only search verb cannot execute its own operands, so a destructive
# string handed to it as a pattern is text, not an action:
#
#     grep -rn "rm -rf /" tests/     <- searching FOR the rule, not running it
#
# Denying those identically to the real command prevents nothing (the same work
# completes by moving the payload into a file, which is not scanned) while
# blocking anyone working ON these rules, and surfaces to the agent as
# ``User denied tool execution`` -- indistinguishable from a human cancelling.
#
# Two conditions make this safe, and BOTH are load-bearing -- getting either one
# wrong re-allows a real wipe:
#
#   1. The glob must be ANCHORED AT THE VERB. ``fnmatch`` is a full match but
#      ``*`` crosses spaces, so a LEADING ``*`` is an unanchored substring
#      test: ``*/grep *`` matches ``rm -rf / /bin/grep x`` -- a genuine
#      root-wipe with a ``/grep `` fragment anywhere in its operand list --
#      and would exonerate it. Only the bare ``<verb> *`` form is safe, because
#      it forces the segment to BEGIN with the verb. Path-qualified
#      invocations (``/usr/bin/grep ...``) are therefore NOT exonerated: a
#      glob cannot express "the first token's basename is the verb", and
#      losing a denial is a worse outcome than a search that still needs
#      rewording.
#
#   2. The view must contain NO shell-active character at all, enforced by
#      :func:`_exception_eligible`. Blocklisting only the openers already
#      known is defeated by the next one -- a
#      bash 5.3 funsub, ``grep x ${ rm -rf /;}``, which the splitter cuts only
#      at the ``;`` so the destructive command stays glued to the search verb.
#      Enumerating opener SPELLINGS is the losing side of that game (the same
#      point applies to any spelling-based recognizer), so the guard is
#      inverted: an eligible view may contain none of ``$`` ``(`` ``)`` ``{``
#      ``}`` `` ` `` ``<`` ``>``. That covers command substitution, process
#      substitution, funsubs, subshells and redirection as a CLASS rather than
#      one opener at a time. Gating the EXCEPTION rather than widening
#      ``_CMD_SPLIT_RE`` keeps the blast radius to this carve-out; the splitter
#      feeds every other rule, which were measured against its behaviour.
#
# The verb list is confined to the ``grep`` family for the same reason. The
# premise of this whole carve-out is that the verb CANNOT execute its operands,
# and that is a property of the specific tool: ``rg --pre <cmd>`` runs a
# preprocessor and ``ack --pager <cmd>`` runs a pager, so
# ``rg --pre sh "rm -rf /tmp/victim" payload.sh`` really does execute. ``grep``
# / ``egrep`` / ``fgrep`` have no flag that spawns a helper, so for them the
# premise holds rather than merely being asserted.
#
# With all of this in force the chaining cases stay denied on the destructive
# SEGMENT in Pass 2 (``grep "x" && <destructive>``); the Pass 1 whole-string
# exception only ever defers to that pass.
#
# Because nothing in an eligible segment executes, whether the literal was
# quoted is irrelevant -- so this needs no quote awareness, which is what keeps
# it compatible with quote-NORMALIZED matching (quoting must never exculpate a
# command that does run).
#
# Deliberately NOT included, pending a maintainer decision:
# ``echo``/``printf`` (inert to execute, but ``>`` is not a segment
# separator, so an exoneration there also covers writing the string to a file)
# and ``git commit -m`` (the arguable non-search verb).
_INERT_SEARCH_VERBS = ("grep", "egrep", "fgrep")
#: Verb-anchored ONLY -- see condition 1 above. A leading ``*`` here would be a
#: bypass, not a convenience.
_INERT_SEARCH_GLOBS: list[str] = [f"{verb} *" for verb in _INERT_SEARCH_VERBS]


def _exception_eligible(view: str) -> bool:
    """Whether a deny-exception may be consulted for ``view`` at all.

    An eligible view must be a SINGLE PLAIN COMMAND: no character from
    :data:`_SHELL_ACTIVE_CHARS`, which covers command substitution, process
    substitution, funsubs, subshells, redirection AND chaining.

    Two independent reasons, each of which was a reachable bypass during review:

    * ``_CMD_SPLIT_RE`` is not a complete execution-boundary oracle -- it does
      not treat ``<(``, ``>(``, ``${`` or a bare ``(`` as a boundary -- so such a
      construct stays glued INSIDE a segment instead of being isolated into its
      own command position, and an exception keyed to the segment's leading verb
      would exonerate the command hiding in it (``grep x <(rm -rf /tmp/v)``,
      ``grep x ${ rm -rf /;}``).
    * A pipeline's later stage can EXECUTE what the search emitted
      (``grep '<destructive>' payload.py | python``).  The pipe is a splitter
      boundary, so the Pass 2 grep segment looks innocent on its own; refusing
      the separators here keeps the Pass 1 whole-string match denying outright
      instead of deferring to that segment.

    Deliberately a character-class test rather than a list of opener spellings:
    the spelling list lost twice during review, once to ``<(`` and once to a
    bash 5.3 funsub.

    Fails CLOSED: an unrecognised construct means no exception, i.e. the deny
    stands.  This gates only the exception path, so no other rule's matching
    behaviour changes.
    """
    return not _SHELL_ACTIVE_CHARS.intersection(view)


#: kiro-cli's display prefix on a shell call's title, lowercased like the views.
_SHELL_TITLE_PREFIX = "running: "


def _exception_applies(view: str, exceptions: list[str]) -> bool:
    """Whether one of *exceptions* exonerates the lowercased *view*.

    The view must be eligible (:func:`_exception_eligible`), and the globs are
    matched against the command behind ONE exact leading ``running: ``. kiro-cli
    titles a shell call ``Running: <command>`` and the deny tiers judge that
    title as a subject of its own, so a verb-anchored glob would otherwise never
    match it and the title would be refused for a command that is exonerated.
    Reading through the prefix keeps condition 1 above intact: the glob still
    has to start at the command's first word, and the title gets the verdict of
    the command it displays, never a weaker one.
    """
    if not exceptions or not _exception_eligible(view):
        return False
    if view.startswith(_SHELL_TITLE_PREFIX):
        view = view[len(_SHELL_TITLE_PREFIX) :]
    return any(fnmatch.fnmatch(view, e.lower()) for e in exceptions)


# Maps a deny pattern to the globs that exonerate it.  When an input matches
# a deny pattern AND one of that pattern's exceptions, the deny is skipped.
# This avoids a blanket allowlist that could bypass unrelated deny rules.
#
# Scoped to the two ``local-destructive`` rm rules: they are plain literal
# strings, so they are the ones an ordinary search for their own subject
# matter trips over.
_DENY_EXCEPTIONS: dict[str, list[str]] = {
    "rm -rf /.*": list(_INERT_SEARCH_GLOBS),
    "rm -rf ~.*": list(_INERT_SEARCH_GLOBS),
}

# The ``chmod``/``chown`` and ``dd`` rows are matched on argv, not as regexes: see
# :mod:`~.argv_rules`. As text they could not tell a verb that runs from the same
# word in another command's arguments (``grep -n 'chmod 777' f``) or a path that
# belongs to another command (``chmod +x a && ls /usr/lib``).


# ── ReDoS mitigation for the regex deny tier ──
# The 137 built-in rule patterns were authored for kiro-cli's linear-time
# (RE2-style) engine.  Under Python's backtracking ``re`` two independent
# pathologies appear on hostile input, so the raw patterns must never be fed to
# ``re.search`` verbatim.  ``_DenyMatcher`` compiles each pattern into a
# behaviourally-identical but linear-time matcher and matches against the FULL
# (untruncated) string, so a destructive needle at any offset is always found.
# All of this is EVALUATION-LAYER only — ``BUILTIN_DENIED_RULES`` (and the
# golden fixture the parity test pins to) stay byte-for-byte unchanged, and the
# human-readable denial reason / SEL audit still report the ORIGINAL pattern.
#
# Pathology 1 — catastrophic (exponential) backtracking.
#   The 46 ``aws-*`` patterns embed the nested-star flag run
#   ``(?:\s+--?[a-z-]+(?:[= ]\S+)?)*``.  Two internal ambiguities make it
#   exponential: (a) ``--?`` and ``[a-z-]+`` can both claim the leading dashes
#   of a flag; (b) a space-separated value ``[= ]\S+`` can equally be read as
#   the next flag.  On input like ``aws -x -x -x …`` (only ~40 repeats / ~124
#   chars) the engine explores 2ⁿ parses before failing — a length bound does
#   NOT help because the blow-up happens well below any sane bound.  We rewrite
#   the run to ``_LINEARIZED_AWS_FLAG_RUN`` which removes BOTH ambiguities
#   (``--?``→``-`` for the flag name, and a negative lookahead so a space value
#   cannot itself be a flag token).  This is provably language-equivalent — see
#   ``test_denied_commands_security`` ReDoS tests and the exhaustive
#   brute-force/directional equivalence checks documented there.
#
# Pathology 2 — polynomial (O(n²)/O(n³)) backtracking.
#   Every ``.*``-prefixed pattern (~50 of them) and the multi-``.*`` chains
#   (e.g. ``python.*open.*/\.ssh/``) are linear/polynomial per pattern but scan
#   the whole string, so across ~123 effective patterns a 20k-char input costs
#   seconds.  These ``.*`` occur ONLY at the TOP LEVEL of the ported patterns
#   (none has a top-level alternation or a top-level ``.+``), so we SPLIT each
#   pattern on its top-level ``.*`` into fixed fragments and existence-match
#   them in order with a monotonically-advancing ``re.search(text, pos)``.  A
#   top-level ``.*`` matches "anything", so "fragment₀ then fragment₁ then …"
#   at leftmost advancing positions is exactly equivalent to the whole regex —
#   verified by exhaustive brute-force + a 40k-input equivalence harness — but
#   runs in O(n) with NO backtracking across the gaps and NO length bound, so a
#   padded needle inside a single un-separated segment (the bypass this fixes)
#   is still caught.  A pattern that is NOT safe to split this way (a top-level
#   alternation, only possible via a user-supplied custom regex — no built-in
#   has one) falls back to a length-bounded ``re.search`` on the linearized
#   form (``_DENY_FALLBACK_SCAN_MAX_CHARS``): correct for short commands and
#   ReDoS-safe, at the cost of not scanning a needle past the bound in such an
#   exotic custom pattern (built-ins are unaffected).
_DENY_FALLBACK_SCAN_MAX_CHARS = 2000

# The dangerous nested-star flag run as it appears (raw) in the aws-* patterns.
_DANGEROUS_AWS_FLAG_RUN = r"(?:\s+--?[a-z-]+(?:[= ]\S+)?)*"
# Linear, language-equivalent replacement (see Pathology 1 above).
_LINEARIZED_AWS_FLAG_RUN = r"(?:\s+-[a-z-]+(?:=\S+| (?!-[a-z-]+(?:[= ]|$))\S+)?)*"

# Pathology 3 — a newline run before a command word (O(n²)).
#   Four rows start each alternative with a command-position opener that takes
#   a newline and then skip ``[\s"'(]*``, which takes newlines too.  On a long
#   run of newlines every newline is a start and each start rescans the rest of
#   the run.  The rewrite drops ``\n`` from the skip: a newline is itself an
#   opener, so a match across one starts at the last newline.  That
#   holds only where the opener begins the pattern or an alternative, which is
#   true of those rows, so only a built-in row's exact text is rewritten; any
#   other pattern, such as a user's own regex, is compiled as written.
_COMMAND_POSITION_SKIP = "(?:\\A|[;&|\\n`]|\\$\\()[\\s\"'(]*"
# The same opener; the skip is ``[\s"'(]`` without ``\n``, as one class.
_LINEARIZED_COMMAND_POSITION_SKIP = (
    "(?:\\A|[;&|\\n`]|\\$\\()"
    "[\\t\\x0b\\x0c\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a"
    "\\u2028\\u2029\\u202f\\u205f\\u3000\"'(]*"
)


def _linearize_deny_pattern(pattern: str) -> str:
    """Rewrite the backtracking constructs into their linear-time equivalents.

    Pure / idempotent.  Touches Pathology 1 (the nested-star flag run) and, in
    a built-in row's text only, Pathology 3 (the command-position skip); the
    top-level ``.*`` gaps are handled structurally by ``_split_deny_frags``.
    """
    linear = pattern.replace(_DANGEROUS_AWS_FLAG_RUN, _LINEARIZED_AWS_FLAG_RUN)
    if pattern in _RULE_ID_BY_PATTERN:
        linear = linear.replace(_COMMAND_POSITION_SKIP, _LINEARIZED_COMMAND_POSITION_SKIP)
    return linear


# ── ReDoS-safety gate for USER-supplied deny regexes ──
# The 137 built-in patterns are ReDoS-safe by construction (the one dangerous
# construct — the aws flag run — is rewritten by ``_linearize_deny_pattern``,
# and the git-publish patterns never reach the regex tier).  But a USER can add
# an ARBITRARY regex via ``POST /api/security/denied-commands/user``; a
# catastrophic-backtracking pattern such as ``(a+)+$`` would then run inside the
# synchronous PreToolUse gate on the event loop and could freeze the gateway
# (2ⁿ backtracking is NOT bounded by scanning a length-limited prefix — the
# blow-up happens far below any byte bound).  ``is_safe_user_regex`` is a
# conservative, stdlib-only STRUCTURAL check used both at the add boundary
# (reject with HTTP 400) and as runtime defense-in-depth in ``_DenyMatcher``
# (an already-stored unsafe pattern is skipped, never executed).
#
# Heuristic (the classic exponential family): a pattern is UNSAFE if it contains
# a QUANTIFIED GROUP — one whose quantifier permits >1 repetitions (``*``,
# ``+``, ``{m,}``, ``{m,n}`` with n>1, ``{n}`` with n>1) — whose body itself
# contains EITHER (a) another quantifier (nested quantifier: ``(X+)+``,
# ``(X*)*``, ``(X?)*`` …) OR (b) a top-level alternation (branch-overlap risk:
# ``(a|a)+``, ``(ab|a)+``).  We deliberately err toward REJECTING a suspicious
# user pattern: built-ins are unaffected (they are added programmatically, never
# through this gate), and a user who hits a false positive can rephrase without
# the nested quantifier.  We first strip the known-safe linearized aws flag run
# so the (harmless) built-in construct is never mistaken for the dangerous
# signature if this ever runs over the effective set.


def _redos_prone(pattern: str) -> bool:
    """Structural exponential-ReDoS heuristic (see the section comment above).

    Robust to malformed / unbalanced input — never raises; returns ``False`` for
    a structure it cannot reason about (``re.compile`` is validated separately by
    callers, and the runtime fallback is length-bounded regardless).
    """
    n = len(pattern)
    i = 0
    # One frame per open group; base frame is the whole pattern.
    stack: list[dict] = [{"has_inner_quant": False, "has_alt": False}]

    def read_quantifier(idx: int) -> "tuple[str | None, int]":
        """Return (kind, new_idx): kind is ``"multi"`` (>1 repetitions possible),
        ``"opt"`` (``?`` or ``{0,1}``), or ``None`` (no quantifier at ``idx``)."""
        if idx >= n:
            return None, idx
        ch = pattern[idx]
        if ch in "*+":
            j = idx + 1
            if j < n and pattern[j] in "?+":  # lazy / possessive-style modifier
                j += 1
            return "multi", j
        if ch == "?":
            j = idx + 1
            if j < n and pattern[j] in "?+":
                j += 1
            return "opt", j
        if ch == "{":
            k = idx + 1
            body: list[str] = []
            while k < n and pattern[k] != "}":
                body.append(pattern[k])
                k += 1
            if k >= n:  # unterminated ``{`` — treat as a literal, no quantifier
                return None, idx + 1
            k += 1  # consume ``}``
            spec = "".join(body)
            if not spec.isascii():  # ``re`` reads only ASCII digits: a literal brace
                return None, idx + 1
            if "," in spec:
                _, _, hi = spec.partition(",")
                hi = hi.strip()
                multi = hi == "" or not hi.isdigit() or int(hi) > 1
            else:
                multi = not spec.isdigit() or int(spec) > 1
            return ("multi" if multi else "opt"), k
        return None, idx

    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            kind, i = read_quantifier(i)
            if kind is not None:
                stack[-1]["has_inner_quant"] = True
            continue
        if c == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            while i < n and pattern[i] != "]":
                if pattern[i] == "\\":
                    i += 1
                i += 1
            i += 1  # consume ``]``
            kind, i = read_quantifier(i)
            if kind is not None:
                stack[-1]["has_inner_quant"] = True
            continue
        if c == "(":
            i += 1
            if i < n and pattern[i] == "?":
                nxt = pattern[i + 1] if i + 1 < n else ""
                if nxt in "=!":  # (?= (?! lookahead — a normal group frame
                    i += 2
                elif nxt == "<" and i + 2 < n and pattern[i + 2] in "=!":
                    i += 3  # (?<= (?<! lookbehind
                else:
                    # (?: , (?i: , (?P<name> … — skip the prefix up to ``:``/``>``
                    j = i + 1
                    while j < n and pattern[j] not in ":>)":
                        j += 1
                    i = j + 1 if j < n and pattern[j] in ":>" else j
            stack.append({"has_inner_quant": False, "has_alt": False})
            continue
        if c == ")":
            grp = stack.pop() if len(stack) > 1 else {"has_inner_quant": False, "has_alt": False}
            i += 1
            kind, i = read_quantifier(i)
            if kind == "multi" and (grp["has_inner_quant"] or grp["has_alt"]):
                return True
            if kind is not None:
                # A quantified group is itself a quantifier in the parent frame.
                stack[-1]["has_inner_quant"] = True
            continue
        if c == "|":
            stack[-1]["has_alt"] = True
            i += 1
            continue
        if c in "*+?{":
            kind, i = read_quantifier(i)
            if kind is not None:
                stack[-1]["has_inner_quant"] = True
            continue
        i += 1
    return False


def is_safe_user_regex(pattern: str) -> bool:
    """Return ``True`` if a USER-supplied deny regex is safe to run on the gate.

    A pattern is safe when it (a) compiles and (b) is NOT flagged by the
    structural exponential-ReDoS heuristic (``_redos_prone``).  Callers — the
    dashboard ``POST /denied-commands/user`` handler and ``_DenyMatcher`` —
    reject/skip a pattern that fails this check so a catastrophic user regex can
    never freeze the synchronous PreToolUse gate.

    The known-safe aws flag runs are stripped before the structural check only
    when the complete pattern is a built-in.  A user pattern wrapping the same
    fragment receives no exemption.

    A pattern with a TOP-LEVEL alternation (``a|b``) is also rejected: it cannot
    be split on ``.*`` for the linear full-length fragment matcher, so it would
    fall back to a length-bounded whole-string scan — which a padded command
    (a needle beyond the bound in one segment) could slip past. No built-in rule
    has top-level alternation; a user can express the same intent as separate
    rules, so rejecting it here closes the truncation-bypass with no coverage
    loss.
    """
    try:
        re.compile(pattern)
    except re.error:
        return False
    scrubbed = pattern
    if pattern in BUILTIN_DENY_PATTERNS:
        scrubbed = pattern.replace(_DANGEROUS_AWS_FLAG_RUN, "").replace(
            _LINEARIZED_AWS_FLAG_RUN, ""
        )
    if _redos_prone(scrubbed):
        return False
    return not _has_top_level_alternation(scrubbed)


def _polynomial_backtracking_prone(pattern: str) -> bool:
    """True if ``pattern`` has two ADJACENT quantified units at one nesting level.

    ``_redos_prone`` catches the EXPONENTIAL family (a quantified group whose
    body quantifies or alternates). This catches the POLYNOMIAL one it lets
    through — ``a+a+$``, ``(a+)(a+)$``, ``\\w+\\d+$``, ``.*.*!`` — where the engine
    redistributes one input run across two greedy units, O(n) ways per start
    position.

    That family is harmless on a length-capped window and NOT harmless without
    one: measured on CPython, ``a+a+$`` against 2,000 ``a``s takes ~3.5s, 4,000
    ~27s, 8,000 ~228s, and the grouped spelling ``(a+)(a+)$`` ~4.1s / ~35s. So
    this predicate gates ONLY the unbounded full-input path. A pattern it flags is
    still enforced, on the bounded engine — the behaviour every such pattern
    already had. It is deliberately not folded into ``is_safe_user_regex``:
    refusing these outright would drop rules that work today, and a rule silently
    not published is the defect this module is fighting, not a fix for it.

    A GROUP is a unit, and counts as quantified when it carries its own
    quantifier (``(ab)+``) OR when its content merely ENDS in one (``(a+)``):
    parentheses do not change how the engine redistributes the run, so
    ``(a+)(a+)$`` backtracks exactly like ``a+a+$``. Resetting state at a group
    boundary — treating a group as opaque — is what let the grouped spelling
    through.

    Conservative and syntactic: adjacency is judged on quantified units with no
    literal between them, so ``a+b+`` (disjoint runs, linear) is flagged too.
    Cheap over-rejection costs a fast path, never enforcement.
    """
    # One frame per nesting level. ``end`` is where the frame's most recent unit
    # ended; ``quantified`` says whether that unit was quantified.
    stack: list[dict] = [{"end": None, "quantified": False, "start": 0}]
    i, n = 0, len(pattern)

    def read_multi_quantifier(idx: int) -> "int | None":
        """Index past a >1-repetition quantifier at ``idx``, or None if absent."""
        if idx >= n:
            return None
        if pattern[idx] in "*+":
            j = idx + 1
            if j < n and pattern[j] in "?+":  # lazy / possessive modifier
                j += 1
            return j
        if pattern[idx] == "{":
            close = pattern.find("}", idx)
            if close != -1:
                body = pattern[idx + 1 : close]
                if body and all(c in "0123456789," for c in body):
                    hi = body.split(",")[-1] or "inf"
                    if hi == "inf" or (hi.isdigit() and int(hi) > 1):
                        return close + 1
        return None

    def record(frame: dict, start: int, end: int, quantified: bool) -> bool:
        """Add a unit to ``frame``; True if it abuts a quantified predecessor."""
        adjacent = quantified and frame["quantified"] and frame["end"] == start
        frame["end"] = end
        frame["quantified"] = quantified
        return adjacent

    while i < n:
        ch = pattern[i]
        if ch == "(":
            stack.append({"end": None, "quantified": False, "start": i})
            i += 1
            # Skip the group's opening construct — (?:, (?=, (?P<name>, …
            if i < n and pattern[i] == "?":
                i += 1
                while i < n and pattern[i] not in ":)":
                    i += 2 if pattern[i] == "\\" else 1
                if i < n and pattern[i] == ":":
                    i += 1
            continue
        if ch == ")" and len(stack) > 1:
            frame = stack.pop()
            after = read_multi_quantifier(i + 1)
            quantified = after is not None or frame["quantified"]
            end = after if after is not None else i + 1
            if record(stack[-1], frame["start"], end, quantified):
                return True
            i = end
            continue
        # A plain unit: an escape, a bracket class, or a single character.
        start = i
        if ch == "\\":
            i += 2
        elif ch == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":  # literal ']' first in the class
                i += 1
            while i < n and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
        else:
            i += 1
        after = read_multi_quantifier(i)
        end = after if after is not None else i
        if record(stack[-1], start, end, after is not None):
            return True
        i = end
    return False


def _has_top_level_alternation(pattern: str) -> bool:
    """True if ``pattern`` has a ``|`` at nesting depth 0.

    A top-level alternation binds looser than concatenation (``a.*b|c`` is
    ``(a.*b)|(c)``), so splitting on top-level ``.*`` would be INCORRECT — such
    a pattern must use the bounded-scan fallback instead.  Bracket classes and
    escapes are skipped so a ``|`` inside ``[...]`` or a literal ``\\|`` does
    not count.
    """
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            while i < n and pattern[i] != "]":
                if pattern[i] == "\\":
                    i += 1
                i += 1
            i += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "|" and depth == 0:
            return True
        i += 1
    return False


def _split_deny_frags(pattern: str) -> list[str]:
    """Split ``pattern`` on its TOP-LEVEL ``.*`` gaps into fixed fragments.

    Only an unescaped ``.`` immediately followed by ``*`` at nesting depth 0 is
    treated as a gap (a ``.?`` / ``.+`` / a nested ``.*`` inside ``(...)`` stays
    inside its fragment and is matched by the real engine).  A lazy (``.*?``) or
    possessive (``.*+``) modifier on the gap is consumed with it — all three
    spellings mean "any run of characters" for an ordered existence-match split,
    and leaving the dangling ``?`` / ``+`` behind would produce a fragment that
    starts with a bare quantifier and fails to compile, silently disabling an
    otherwise-valid user rule.  Empty fragments (from a leading/trailing/adjacent
    ``.*``) are dropped — a leading/trailing ``.*`` is redundant under
    ``re.search`` and an interior empty cannot occur because two adjacent
    top-level ``.*`` collapse to one gap.
    """
    frags: list[str] = []
    cur: list[str] = []
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            cur.append(pattern[i : i + 2])
            i += 2
            continue
        if c == "[":
            j = i + 1
            if j < n and pattern[j] == "^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                if pattern[j] == "\\":
                    j += 1
                j += 1
            j += 1
            cur.append(pattern[i:j])
            i = j
            continue
        if c == "(":
            depth += 1
            cur.append(c)
            i += 1
            continue
        if c == ")":
            depth -= 1
            cur.append(c)
            i += 1
            continue
        if c == "." and depth == 0 and i + 1 < n and pattern[i + 1] == "*":
            frags.append("".join(cur))
            cur = []
            i += 2
            # Absorb a lazy/possessive modifier on the gap (``.*?`` / ``.*+``);
            # otherwise the dangling ``?`` / ``+`` becomes a fragment-leading
            # quantifier that fails to compile and disables the whole rule.
            if i < n and pattern[i] in "?+":
                i += 1
            continue
        cur.append(c)
        i += 1
    frags.append("".join(cur))
    return [f for f in frags if f]


def _frags_can_underconsume(frags: list[str]) -> bool:
    """True if the forward-only fragment matcher could MISS a real match.

    The linear matcher searches each fragment in order with an advancing
    ``re.search(text, pos)`` and cannot backtrack across a ``.*`` gap boundary.
    So if a NON-FINAL fragment ends in a greedy, variable-width quantifier
    (``.+`` / ``x*`` / ``\\S+`` / ``(...)+`` / ``a{2,}``), that fragment greedily
    consumes characters the NEXT fragment needs — e.g. ``rm .+`` in
    ``rm .+ .* --no-preserve-root`` eats ``x--no-preserve-root`` so the tail
    fragment never matches, a FALSE NEGATIVE that lets a denied command through.
    Real ``re.search`` would backtrack; the linear matcher won't.

    A lazy (``*?`` / ``+?`` / ``{m,}?``) trailing quantifier consumes minimally,
    so it CANNOT over-consume — those are safe. Only the FINAL fragment's greedy
    tail is harmless (nothing follows it). When this returns True the matcher
    routes to the bounded whole-regex path (exact ``re.search`` semantics on a
    length-capped window) instead of the linear split.
    """
    for frag in frags[:-1]:
        s = frag.rstrip()
        if not s:
            continue
        last = s[-1]
        # A lazy modifier (``*?`` / ``+?`` / ``}?``) consumes minimally → safe.
        if last == "?" and len(s) >= 2 and s[-2] in "*+}":
            continue
        if last in "*+":
            # Count preceding backslashes: an odd count means the quantifier is
            # escaped (a literal ``\*``/``\+``), which does not over-consume.
            j = len(s) - 2
            bs = 0
            while j >= 0 and s[j] == "\\":
                bs += 1
                j -= 1
            if bs % 2 == 0:
                return True
        elif last == "}":
            # ``{m,}`` / ``{m,n}`` — an open-ended (``,``-bearing) count is
            # variable-width and greedy; ``{m}`` (exact) is fixed-width, safe.
            open_idx = s.rfind("{")
            if open_idx >= 0 and "," in s[open_idx + 1 : -1]:
                return True
    return False


def _one_line_fixed_width(frag: str) -> bool:
    """True when every match of ``frag`` has the same length and holds no line break.

    Syntactic and conservative: no quantifier, ``{``, alternation, group,
    back-reference, ``$`` or ``\\Z``; an escape is punctuation or one of ``\\b \\A
    \\d \\w \\S``; a character class must not match a line break. The leftmost
    match of such a fragment is also its earliest-ending one, so a forward walk that
    takes it can never strand a later fragment the whole regex would have matched.
    """
    i, n = 0, len(frag)
    while i < n:
        c = frag[i]
        if c == "\\":
            nxt = frag[i + 1 : i + 2]
            if (nxt.isalnum() and nxt not in "bAdwS") or nxt == "\n":
                return False
            i += 2
        elif c == "[":
            j = i + (2 if frag[i + 1 : i + 2] == "^" else 1)
            j += 1 if frag[j : j + 1] == "]" else 0
            while j < n and frag[j] != "]":
                j += 2 if frag[j] == "\\" else 1
            try:
                if re.fullmatch(frag[i : j + 1], "\n", re.IGNORECASE):
                    return False
            except re.error:
                return False
            i = j + 1
        elif c in "*+?{}()|$\n":
            return False
        else:
            i += 1
    return True


def _exact_split(linear: str, frags: list[str]) -> bool:
    """True when the uncapped walk over ``frags`` gives ``re.search``'s answer.

    Every fragment before the last must pass ``_one_line_fixed_width`` (one fragment
    has none before it), and the pattern must be free of polynomial backtracking,
    since the walk has no length cap. With several fragments a possessive ``.*+``
    also keeps the capped engine: that gap never gives back what it took, and the
    walk reads it as a plain ``.*``.
    """
    fixed = all(_one_line_fixed_width(f) for f in frags[:-1])
    if len(frags) > 1 and ".*+" in linear:
        return False
    return fixed and not _polynomial_backtracking_prone(linear)


def _line_walk(frag_res: "list[re.Pattern[str]]", text: str) -> bool:
    """The fragment walk with every gap kept inside one line, as the whole regex's is.

    Every fragment before the last holds no line break, so they sit on one line,
    searched in order up to its end; the last one may start no later than that end.
    Its leftmost match is reused while it starts at or after ``pos``, so the walk
    stays linear in ``text``.
    """
    *heads, last = frag_res
    hit: "re.Match[str] | None" = None
    start = 0
    while start <= len(text):
        end = text.find("\n", start)
        end = len(text) if end < 0 else end
        pos = start
        for frag_re in heads:
            m = frag_re.search(text, pos, end)
            if m is None:
                break
            pos = m.end()
        else:
            if hit is None or hit.start() < pos:
                hit = last.search(text, pos)
                if hit is None:
                    return False
            if hit.start() <= end:
                return True
        start = end + 1
    return False


def _matches_full_input(pattern: str) -> bool:
    """True when :class:`_DenyMatcher` scans the WHOLE input for ``pattern``.

    A pattern reaches the length-bounded window (``_DENY_FALLBACK_SCAN_MAX_CHARS``)
    unless it is a parity-tested built-in, splits into exactly one fragment, or
    splits into several whose non-final ones have a fixed width and hold no line
    break (``_exact_split``). In those cases the forward-only walk finds a match
    exactly when the whole regex does, so it runs over the full input without the cap.

    This exists so a caller can ask the question BEFORE publishing a rule, rather
    than discovering after the fact that the row it advertised as enforcing is
    bypassable by padding the command past the cap. ``_DenyMatcher.__init__``
    decides the same thing from the fragments it already computed;
    ``test_deny_matcher_full_input_agreement`` pins the two to the same answer so
    this predicate cannot drift away from the matcher it describes.
    """
    linear = _linearize_deny_pattern(pattern)
    if _has_top_level_alternation(linear):
        return False
    try:
        frags = _split_deny_frags(linear)
    except re.error:
        return False
    if _frags_can_underconsume(frags):
        return False
    return len(frags) == 1 or _exact_split(linear, frags)


class _DenyMatcher:
    """A ReDoS-safe, full-length matcher for a single deny regex.

    Built once per pattern (memoized in ``_DENY_MATCHER_CACHE``).  ``match``
    returns whether the ORIGINAL pattern would match anywhere in ``text``:

    * Fragment path (built-ins, and any pattern ``_exact_split`` accepts) — the
      pattern is split on its top-level ``.*`` gaps and the fragments are searched
      in order with an advancing ``re.search(text, pos)`` (equivalent to
      ``frag0.*frag1.*…`` but linear-time, no length bound). The 137 built-ins
      were authored for kiro-cli's RE2-style engine and are parity-tested to be
      fragment-safe. Any other pattern takes this path only when every fragment
      before the last has a fixed width and holds no line break, and then each
      gap stays inside one line (``_line_walk``), which makes the walk exact.
    * Bounded path (every other user or edition pattern, and any built-in with a
      top-level alternation) — compiled whole and matched against a
      length-bounded prefix, giving EXACT ``re.search`` semantics (backtracking
      preserved). The walk commits to each fragment's first match and cannot
      backtrack across a ``.*`` gap, so a pattern like ``(ab|a).*b`` (or a greedy
      ``rm .+.*x``) would UNDER-match there and let a denied command through.
      ReDoS-safe because ``is_safe_user_regex`` already rejected
      catastrophic-backtracking patterns at add-time and here.

    Defense-in-depth: a pattern that fails ``is_safe_user_regex`` (a
    catastrophic-backtracking construct, only reachable via an already-stored
    USER custom regex — built-ins are safe by construction) is DISABLED — the
    matcher never runs it and never matches, logged once.  This guarantees the
    synchronous PreToolUse gate cannot be frozen even if such a pattern slipped
    into the config before the add-time check existed.  A malformed pattern
    (``re.error``) is likewise disabled so one bad rule cannot wedge the gate.
    """

    __slots__ = ("_frag_res", "_whole_re", "_bounded", "_by_line", "_disabled", "_grants_argv")

    def __init__(self, pattern: str) -> None:
        # The grants row is matched in code, and its pattern never matches as a
        # regex: see ``denied_rules_tables._grants_argv_hit``.
        self._grants_argv = pattern == _GRANTS_ARGV_PATTERN
        self._frag_res: "list[re.Pattern[str]]" = []
        self._whole_re: "re.Pattern[str] | None" = None
        self._bounded = False
        self._by_line = False
        self._disabled = False
        if not is_safe_user_regex(pattern):
            # Either malformed or ReDoS-prone — refuse to run it (built-ins never
            # reach this branch; they are safe by construction).
            logger.warning("Disabling unsafe/malformed denied-command regex %r", pattern)
            self._disabled = True
            return
        linear = _linearize_deny_pattern(pattern)
        # A pattern that is not a built-in takes the forward-only fragment walk
        # only where the walk is exact (``_exact_split``); elsewhere the walk would
        # UNDER-match (``(ab|a).*b``, greedy ``.+`` before ``.*``) and let a denied
        # command through, so the exact bounded engine keeps it.
        is_builtin = pattern in _RULE_ID_BY_PATTERN
        try:
            frags = None if _has_top_level_alternation(linear) else _split_deny_frags(linear)
            # A pattern with NO top-level ``.*`` splits into exactly one fragment,
            # and a one-fragment match IS ``re.search`` over the whole input. With
            # several fragments, a fixed-width fragment's leftmost match from
            # ``pos`` is also its earliest-ending one, so when every fragment
            # before the last is fixed-width and holds no line break, the walk
            # with each gap kept inside one line (``_line_walk``, as the whole
            # regex's ``.`` is) finds a match exactly when the whole regex does.
            # Such a pattern gets FULL-INPUT matching
            # whoever authored it: a rule that only scans a 2000-char prefix is
            # bypassed by padding, which is not a control the Settings panel
            # should show as enforcing.
            #
            # Gated on ``_polynomial_backtracking_prone``: removing the length cap
            # also removes what made POLYNOMIAL backtracking harmless. ``a+a+$``
            # passes ``is_safe_user_regex`` (it is not the exponential shape) and
            # measures ~3.5s against 2,000 characters, which is a stall of the
            # synchronous gate. Such a pattern keeps the bounded engine it already had;
            # only patterns that are free to run unbounded get the full-input path.
            if (
                frags is None
                or _frags_can_underconsume(frags)
                or not (is_builtin or _exact_split(linear, frags))
            ):
                # Bounded whole-regex: exact ``re.search`` semantics on a
                # length-capped window.  ReDoS-safe because ``is_safe_user_regex``
                # above already rejected catastrophic patterns.
                self._whole_re = re.compile(linear, re.IGNORECASE)
                self._bounded = True
            else:
                self._frag_res = [re.compile(f, re.IGNORECASE) for f in frags]
                self._by_line = not is_builtin and len(frags) > 1
        except re.error:
            logger.warning("Skipping malformed denied-command regex %r", pattern)
            self._disabled = True

    def match(self, text: str) -> bool:
        if self._disabled:
            return False
        if self._grants_argv:
            return _grants_argv_hit(text)
        if self._bounded:
            if self._whole_re is None:
                return False
            # DOCUMENTED TRADE-OFF: the bounded path scans only the first
            # ``_DENY_FALLBACK_SCAN_MAX_CHARS`` chars. Python's backtracking ``re``
            # cannot give exact ``re.search`` semantics AND full-input AND
            # ReDoS-safety at once — a polynomial (non-catastrophic, so
            # is_safe_user_regex-accepted) user pattern like ``(ab|a).*b`` is
            # O(n²), which would freeze the gate on a large input without this
            # cap (true full-input would need a linear RE2 engine — a dependency
            # the project deliberately avoids). Scope of the residual: this path
            # is reached only by a pattern that NEEDS the exact engine — one with
            # a top-level alternation, or a fragment before a ``.*`` gap that is
            # not fixed-width. A pattern the walk matches exactly (``_exact_split``)
            # takes the full-input path whoever authored it (built-in, edition or
            # user-added); and an edition rule that WOULD land here is not
            # published at all (``edition_denied_rules``), since a rule enforced
            # only over a prefix is bypassable by padding. See security.md.
            return self._whole_re.search(text[:_DENY_FALLBACK_SCAN_MAX_CHARS]) is not None
        if self._by_line:
            return _line_walk(self._frag_res, text)
        # An empty fragment list means the pattern reduced to ``.*`` (matches
        # everything).  No built-in does this, but stay fail-open-safe: only a
        # literal ``.*`` custom rule would, and it legitimately matches all.
        pos = 0
        for frag_re in self._frag_res:
            m = frag_re.search(text, pos)
            if m is None:
                return False
            pos = m.end()
        return True


_DENY_MATCHER_CACHE: dict[str, _DenyMatcher] = {}


def _deny_matcher(pattern: str) -> _DenyMatcher:
    """Return the memoized :class:`_DenyMatcher` for ``pattern``."""
    matcher = _DENY_MATCHER_CACHE.get(pattern)
    if matcher is None:
        matcher = _DenyMatcher(pattern)
        _DENY_MATCHER_CACHE[pattern] = matcher
    return matcher


#: The refusal prefix, exported so guards cannot drift from the producer.
#: ``RecoveryCard.tsx`` parses refusals with
#: ``/Blocked by security policy:\s*(.+?)\s*$/gm`` — GLOBAL and per-line — so any
#: line carrying this literal is read as a deny pattern.  An operator note is
#: emitted on its own line, which means a note containing this literal would be
#: parsed as a SECOND, fabricated pattern.  Callers that accept operator text
#: reject or drop it on this constant (see ``hooks.resolve_denied_notes`` and the
#: dashboard add handler) rather than hardcoding the string again.
DENY_REASON_PREFIX = "Blocked by security policy: "

#: The form to GUARD against, which is NOT the form we emit. ``RecoveryCard``'s
#: regex is ``Blocked by security policy:\s*`` — the whitespace after the colon is
#: optional — so ``"Blocked by security policy:forged"`` parses as a refusal line
#: while NOT containing :data:`DENY_REASON_PREFIX` (which carries a trailing
#: space). Guarding on the full prefix therefore leaves a bypass. Derived from the
#: same string so the two can never drift apart.
DENY_REASON_MATCH_PREFIX = DENY_REASON_PREFIX.rstrip()


# Suspicious bash patterns to flag during audit
SUSPICIOUS_BASH_PATTERNS: list[str] = [
    "curl * | bash",
    "curl * | sh",
    "wget * | bash",
    "| bash",
    "| sh",
    "| python",
    "| perl",
    "rm -rf /",
    "rm -rf ~",
    "rm -rf /*",
    "find * -delete",
    "find * -exec rm",
    "find * -exec shred",
    "xargs rm",
    "git clean -f",
    "shred ",
    "truncate ",
    "> /dev/sd",
    "mkfs.",
    "dd if=",
    "chmod 777",
    "chmod */usr/",
    "chmod */etc/",
    "chmod */sbin/",
    "chmod */boot/",
    "chmod */lib/",
    "chmod */lib64/",
    "chown */usr/",
    "chown */etc/",
    "chown */sbin/",
    "chown */boot/",
    "chown */lib/",
    "chown */lib64/",
    "eval $(",
    "base64 -d",
    "nc -e",
    "ncat -e",
    "/dev/tcp/",
    "xp_cmdshell",
    "GRANT ALL",
    "DROP DATABASE",
    "DROP TABLE",
    "TRUNCATE TABLE",
    "aws iam create-access-key",
    "aws sts assume-role",
    "export AWS_SECRET",
    "export AWS_ACCESS",
    "curl * -d @",
    "curl * --data @",
    "curl * -F file=@",
    "curl -d @",
    "curl --data @",
    "curl -F file=@",
    "wget --post-file",
    "nc * < ",
    # PowerShell and cmd forms of several actions above, checked on every platform.
    "| iex",
    "| invoke-expression",
    "remove-item*-recurse",
    "rd /s /q",
    "certutil -decode",
    "-encodedcommand",
    "icacls*/grant*everyone",
    "setx aws_secret",
    "setx aws_access",
    " -infile",
    "vssadmin delete shadows",
]


def _deny_pattern_matches(pattern: str, text: str, is_regex: bool) -> bool:
    """Match ``text`` (already lowercased) against a deny ``pattern``.

    Regex tier: matched via ``_deny_matcher`` (a memoized, ReDoS-safe
    *linear-time* matcher for the raw pattern — see the ReDoS-mitigation notes
    on ``_DenyMatcher``).  The matcher scans the FULL string, so a destructive
    needle at any offset (e.g. after a long benign prefix inside one un-split
    shell segment) is found — no length truncation.  A malformed stored pattern
    (``re.error``) is treated as a non-match so a single bad custom rule cannot
    wedge the whole gate — other rules still enforce.  Glob tier: ``fnmatch``
    (case-insensitive), unchanged.
    """
    if is_regex:
        return _deny_matcher(pattern).match(text)
    return fnmatch.fnmatch(text, pattern.lower())


def _deny_reason(
    matched: str,
    reason_notes: "dict[str, str] | None",
    *,
    note_override: str = "",
    diagnostic: "RefusalDiagnostic | None" = None,
) -> str:
    """Refusal text for *matched*, with the operator note on a SECOND line.

    The first line is byte-for-byte what it has always been. That is load bearing,
    not stylistic: ``RecoveryCard.tsx`` extracts the pattern with
    ``/Blocked by security policy:\\s*(.+?)\\s*$/gm`` -- per-line and end-anchored --
    so anything appended to the SAME line is captured as part of the pattern, and
    ``_denied_by`` in the test suite partitions on the exact
    ``"Blocked by security policy: "`` separator.  A note therefore goes on its own
    line, where both readers ignore it.

    Built-in rules never carry a note (the map holds user patterns only), so for them
    this returns exactly the historical string -- unless the caller passes
    *note_override*, which the argv-structural floor uses to say why a pattern the
    input does not literally match was still the rule that fired.  Without it the
    reported pattern is the rule's catalog regex, which for that path provably
    cannot match the input, so the reason names a cause the reader can disprove.

    *diagnostic* appends a THIRD line naming the rule id, the deciding component and
    the matched span's offsets and character-class shape (see
    :mod:`kiro_crew.security.diagnostics`).  It is opt-in per call site rather than
    always-on, and the split is not cosmetic: a pattern-tier denial's first line
    already IS the accurate cause, so a diagnostic there would add a line to every
    ordinary refusal for no information, while a STRUCTURAL denial reports a pattern
    the input cannot match and is the case an agent cannot diagnose at all.  So the
    tiers that decide on argv shape pass one and the pattern tiers do not, which is
    also why a plain catalog refusal stays exactly one line.

    Module-level rather than a closure because EVERY tier that can refuse must emit
    the identical micro-format: a second producer would be free to drift from the
    three consumers that parse it.
    """
    head = f"{DENY_REASON_PREFIX}{matched}"
    note = (note_override or (reason_notes or {}).get(matched, "")).strip()
    reason = f"{head}\n{note}" if note else head
    if diagnostic is None:
        return reason
    return annotate_refusal(reason, diagnostic)


# ── Environment Credential Exfiltration Detection ──
# Attackers can read AWS credentials from environment variables without
# touching the filesystem, bypassing is_sensitive_path/bash checks.
# Block: declare -p AWS_SECRET*, env | grep AWS_, printenv AWS_,
#         awk 'ENVIRON["AWS_*"]', export -p | grep AWS_

# Keyed by the rule id a refusal's diagnostic line names; these rules have no catalog row.
_ENV_CRED_PATTERNS: dict[str, re.Pattern[str]] = {
    # declare -p AWS_SECRET_ACCESS_KEY / declare -p AWS_SESSION_TOKEN
    "keystone-env-cred-declare": re.compile(
        r"declare\s+(?:-[a-zA-Z]+\s+)*-?p\s+AWS_(?:SECRET|SESSION|SECURITY)",
        re.IGNORECASE,
    ),
    # echo $AWS_SECRET* / echo ${AWS_SECRET*}
    "keystone-env-cred-echo": re.compile(
        r"(?:echo|printf|cat)\s+.*\$\{?AWS_(?:SECRET|SESSION|SECURITY)",
        re.IGNORECASE,
    ),
    # awk ENVIRON["AWS_SECRET*"] / awk ENVIRON["AWS_SESSION*"]
    "keystone-env-cred-awk-environ": re.compile(
        r"awk\s+.*ENVIRON\s*\[\s*[\"']AWS_(?:SECRET|SESSION|SECURITY)",
        re.IGNORECASE,
    ),
    # python/ruby/node reading os.environ for AWS secrets
    "keystone-env-cred-interpreter": re.compile(
        r"(?:python|ruby|node|perl)\S*\s+.*(?:os\.environ|ENV|process\.env)"
        r".*AWS_(?:SECRET|SESSION|SECURITY)",
        re.IGNORECASE,
    ),
}

# Two intents this tier and the deny catalog express identically: an environment
# dump piped through grep/awk/sed for AWS variables, and ``printenv`` naming a
# secret-bearing variable directly. They are held as CATALOG RULE IDS and resolved
# from ``BUILTIN_DENIED_RULES`` -- never from the user's effective set -- so this
# tier runs exactly the regex the catalog publishes and still refuses when the
# catalog rule is opted out. Naming the rule rather than keeping a second reference
# to its pattern is what makes "one regex per intent" structural: there is no
# parallel constant here that could be edited alone, and the two had already
# drifted in the dangerous direction once (the keystone covered three full variable
# names while the catalog covered every secret-bearing prefix, so the tier that
# cannot be switched off was the weaker of the two). The id tuple lives in
# ``denied_rules_tables`` because it is also part of the floor set Settings
# renders locked (``floor_enforced_builtin_command_ids``).

# Resolved eagerly and without a default, so a renamed rule id fails loudly at
# import instead of silently shrinking the tuple and retiring the always-on block.
_ENV_CRED_SHARED_RULES: tuple[DeniedCommandRule, ...] = tuple(
    next(rule for rule in BUILTIN_DENIED_RULES if rule.id == rule_id)
    for rule_id in _ENV_CRED_SHARED_RULE_IDS
)

_ENV_CRED_DENIAL_REASON = "Blocked: command reads AWS credentials from environment variables"


def _check_env_credential_access(command: str) -> str | None:
    """Detect attempts to read AWS credentials from environment variables.

    Returns the refusal, its last line naming the rule that fired, or None.

    The shared rules run through the same ``_deny_matcher`` the catalog tier uses,
    not a raw ``re.search``. Sharing the regex TEXT alone is not enough: this tier
    applies no length cap of its own -- its only production caller,
    ``paths.is_sensitive_bash_command``, refuses a command over
    ``MAX_SCANNABLE_COMMAND_CHARS`` (20480 characters) first, which still admits
    thousands of characters -- and an ordered-existence pattern
    (``dump .* | .* filter .* selector``) under Python's backtracking engine is
    superlinear in the number of candidate pipes and filter words -- seconds on a
    few thousand characters, against milliseconds on the linear fragment matcher --
    so a raw search here would hand a long crafted command a stall of the
    synchronous PreToolUse gate that the catalog tier is already immune to.
    """
    for rule in _ENV_CRED_SHARED_RULES:
        if _deny_matcher(rule.pattern).match(command):
            diagnostic = refusal_diagnostic(rule.id, "env-credential", command)
            return annotate_refusal(_ENV_CRED_DENIAL_REASON, diagnostic)
    for rule_id, pattern in _ENV_CRED_PATTERNS.items():
        if match := pattern.search(command):
            diagnostic = refusal_diagnostic(rule_id, "env-credential", command, match.span())
            return annotate_refusal(_ENV_CRED_DENIAL_REASON, diagnostic)
    return None


# This module is the import path of every name the rule catalog offers. The resolvers, the
# matcher and the refusal producer above stay here; the catalog and the tables keyed to it
# live in the owner modules below, and a write through this module (a patch) reaches every
# module holding the name (:mod:`kiro_crew._facade_mirror`). The header binds the tables
# ``deny_gate`` reads through this module on every call, so those reads stay plain lookups.
# Owners never import this module. New work goes to the owner of its responsibility:
#   ``denied_rules_catalog`` -- the row type and the built-in rows
#   ``denied_rules_tables`` -- the lookups, floor rule id sets and notes keyed to the rows
from kiro_crew import _facade_mirror  # noqa: E402

#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.security.denied_rules_catalog",
    "kiro_crew.security.denied_rules_tables",
)  # the loop below imports them in this order
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.security.denied_rules_catalog import (  # noqa: F401
        _AWS_SECRET_VAR_NAMES,
        _AWS_SECRET_WORD_PREFIXES,
        _AWS_SECRET_WORDS,
        _AWS_TEXT_VAR_SELECTOR,
        _AWS_VAR_SELECTOR,
        _ENV_DUMP_AWK_SED_AWS_PATTERN,
        _ENV_DUMP_GREP_AWS_PATTERN,
        _ENV_DUMP_VERBS,
        _NAME_END,
        _NETCAT_EXEC_PATTERN,
        _POWERSHELL_DOWNLOAD,
        _POWERSHELL_WEB,
        _PRINTENV_AWS_SECRET_PATTERN,
        _aws_secret_word_prefix_alternation,
        _powershell_gap,
    )
    from kiro_crew.security.denied_rules_tables import (  # noqa: F401
        _FLOOR_ENFORCED_RULE_IDS,
        _GIT_PUBLISH_RULE_CATEGORY,
        _GIT_PUBLISH_RULES,
        _GIT_PUBLISH_UNGATED_RULE_IDS,
        _GRANTS_EXEC_OWNER_RE,
        _GRANTS_EXEC_RE,
        _GRANTS_GAP_RE,
        _GRANTS_LETTER_RE,
        _GRANTS_NAME_CORE_RE,
        _GRANTS_NAME_HEAD_RE,
        _GRANTS_NAME_TAIL_RE,
        _GRANTS_SINK_FIXED_MAX,
        _GRANTS_SINK_FIXED_RE,
        _GRANTS_SINK_NAME_RE,
        _GRANTS_SINK_PAREN_RE,
        _GRANTS_SINK_VERB_RE,
        _GRANTS_SINK_WORD_RE,
        _GRANTS_SPACE_RE,
        _GRANTS_SPAWN_RE,
        _GRANTS_SYNC_RE,
        _GRANTS_VERB_RE,
        _GRANTS_WORD_CHAR_RE,
        _GRANTS_WORD_RE,
        _INTERPRETER_RULE_IDS,
        _QUOTE_RE,
        _SELF_PROTECTION_FLOOR_RULE_IDS,
        _SELF_PROTECTION_UNGATED_FLOOR_IDS,
        _grants_argv_literal_hit,
        _grants_sink_string_hit,
        _is_quoted_name,
        _sink_ends_at,
        _sink_opens,
        floor_enforced_builtin_command_ids,
    )
