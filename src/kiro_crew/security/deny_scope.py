"""How far up the chat modes a denied-command rule reaches: its scope stop.

Each rule the owner turned on has a stop on the ladder ``normal`` <
``approve_for_me`` < ``trust`` < ``yolo``. The rule applies in every mode from
Normal up to and including its stop: its override card shows there and that
mode never answers it. In a mode above the stop the rule is skipped: the mode
answers the card the way a live YOLO always did (``grant_answers``), so the call
is judged again with only that rule waived and the waiver is audited. ``off`` is
the rule turned off, kept where it always was (``enabled_ids`` for a built-in,
``enabled`` for a custom rule), so a stop is stored only for a rule that is on.
Reads (``trust_reads``) has no stop of its own: it ranks with Normal.

The stops live in ``denied_commands.json`` under ``scope``, keyed by built-in
rule id or custom rule id. A rule on with no entry stops at Trust. Two bounds hold
whatever the file says (docs/decisions, "what Trust and YOLO answer"):

* a rule held for a person (:func:`held_for_a_person`) stops at YOLO, so its card
  shows on every call in every mode, and nothing remembers an answer to it;
* any other rule stops at Trust at most, so YOLO never shows its card.

A rule with no override card at all (a floor, a self-guard key, a governance pin,
an overlay pattern) has no stop: it refuses flatly in every mode, and the scope is
never read for it.

An organisation's policy can raise a rule's stop (``deny_rule_min_stop``,
:func:`policy_min_stop`), up to YOLO: a rule that is on reaches at least that stop,
whatever the file and the bounds above say. It never turns a rule on; a policy keeps
a rule on with a ``commands`` pin.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from kiro_crew.security.denied_rules import _rule_id_for_pattern

STOP_OFF = "off"
STOP_NORMAL = "normal"
STOP_APPROVE_FOR_ME = "approve_for_me"
STOP_TRUST = "trust"
STOP_YOLO = "yolo"
#: Every stop, lowest first: the order of the Settings slider.
STOPS = (STOP_OFF, STOP_NORMAL, STOP_APPROVE_FOR_ME, STOP_TRUST, STOP_YOLO)
#: The stops a rule that is on may carry in the file's ``scope`` map.
ON_STOPS = frozenset(STOPS[1:])
_RANK = {stop: rank for rank, stop in enumerate(STOPS)}
#: A chat mode's place on the ladder. Reads follows Normal; an unknown mode
#: ranks with Normal, where every rule that is on applies.
_MODE_RANK = {
    STOP_NORMAL: 1,
    "trust_reads": 1,
    STOP_APPROVE_FOR_ME: 2,
    STOP_TRUST: 3,
    STOP_YOLO: 4,
}

#: The stop of a rule turned on with no stop of its own, and the highest one the
#: owner's file can give it: every mode but YOLO shows its card.
DEFAULT_STOP_ORDINARY = STOP_TRUST
#: The stop of a rule held for a person (:func:`held_for_a_person`), whatever the
#: file says: every mode shows its card.
DEFAULT_STOP_HELD = STOP_YOLO

#: Rules held for a person: a whole-disk or home wipe.
HELD_FOR_A_PERSON_RULE_IDS = frozenset(
    {
        "local-destructive-rm-rf-root",
        "local-destructive-rm-rf-home",
        "local-destructive-mkfs",
        "local-destructive-dd-of-device",
    }
)
#: Rule-id prefixes held for a person: a push to a protected or unreadable branch
#: lands on a shared remote, and a reverse shell hands the machine to someone else.
HELD_FOR_A_PERSON_PREFIXES = ("git-publish-", "reverse-shell-")


def held_for_a_person(key: str) -> bool:
    """Whether the rule *key* names (an id or a pattern) is held for a person."""
    rule_id = _rule_id_for_pattern(key) or key
    return rule_id in HELD_FOR_A_PERSON_RULE_IDS or rule_id.startswith(HELD_FOR_A_PERSON_PREFIXES)


def default_stop(key: str) -> str:
    """The stop of the rule *key* names while it is on with no stop of its own."""
    return DEFAULT_STOP_HELD if held_for_a_person(key) else DEFAULT_STOP_ORDINARY


def bounded(stop: str, key: str) -> str:
    """The file's *stop* inside the bounds of the rule *key* names: a held rule reads
    :data:`DEFAULT_STOP_HELD`, any other at most :data:`DEFAULT_STOP_ORDINARY`."""
    if held_for_a_person(key):
        return DEFAULT_STOP_HELD
    return min(stop, DEFAULT_STOP_ORDINARY, key=lambda s: _RANK.get(s, _RANK[STOP_YOLO]))


def higher(a: str, b: str) -> str:
    """The higher of two stops; an unknown stop reads as YOLO, the tightest."""
    return max(a, b, key=lambda stop: _RANK.get(stop, _RANK[STOP_YOLO]))


def policy_min_stop(rule_id: str) -> str:
    """The lowest stop the installed policy lets the rule *rule_id* sit at while on.

    The higher of the policy's ``deny_rule_min_stop`` entry for *rule_id* and its
    ``*`` entry; ``normal`` (no minimum) when it names neither. A memory read of
    the installed ceiling, so it is safe on the event loop. A ceiling that cannot
    be read answers YOLO, so no mode answers a card on a guess.
    """
    try:
        from kiro_crew.platform.context import current_context

        mins = getattr(current_context().governance, "deny_rule_min_stop", None) or {}
        return higher(mins.get("*", STOP_NORMAL), mins.get(rule_id, STOP_NORMAL))
    except Exception:
        return STOP_YOLO


def applies_in(stop: str, mode: str) -> bool:
    """Whether a rule at *stop* applies (shows its card, unanswered) in chat *mode*.

    An unknown stop reads as YOLO, the tightest: it applies in every mode.
    """
    return _MODE_RANK.get(mode, 1) <= _RANK.get(stop, _RANK[STOP_YOLO])


def scope_map(state: Any) -> dict[str, str]:
    """The file's ``scope`` map from *state*, keeping only well-formed entries."""
    raw = state.get("scope") if isinstance(state, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if isinstance(k, str) and k and isinstance(v, str) and v in ON_STOPS
    }


def stop_in_state(state: Any, key: str, edition_rules: Iterable[Any] = ()) -> str:
    """The stop of the rule refusal *key* names, read from the file *state*.

    *key* is a rule id or a pattern. Every rule that is on and that it can name
    counts: the built-in rule it resolves to, each *edition_rules* row and each
    custom rule with that pattern (the gate keeps one copy of equal patterns).
    Each one reads its own entry or its default, inside its bounds (:func:`bounded`)
    and raised to the policy's minimum for it (:func:`policy_min_stop`), and the
    strictest stop wins.
    """
    scope = scope_map(state)
    ids = rule_ids_in_state(state, key, edition_rules)
    stops = [
        higher(bounded(scope.get(i) or default_stop(key), key), policy_min_stop(i)) for i in ids
    ]
    return max(stops, key=lambda stop: _RANK.get(stop, _RANK[STOP_YOLO]))


def rule_ids_in_state(state: Any, key: str, edition_rules: Iterable[Any] = ()) -> set[str]:
    """The ids of the rules that are on in *state* and that the refusal *key* names.

    The rules :func:`stop_in_state` reads; never empty: *key* itself when none is on.
    """
    from kiro_crew.config.fields import _coerce_bool
    from kiro_crew.security.denied_rules import owner_enabled_rule_ids

    st = state if isinstance(state, dict) else {}
    lists = [
        v if isinstance(v, list) else [] for v in (st.get("enabled_ids"), st.get("disabled_ids"))
    ]
    on = owner_enabled_rule_ids(
        [i for i in lists[0] if isinstance(i, str)],
        [i for i in lists[1] if isinstance(i, str)],
        _coerce_bool(st.get("disable_all", False), default=False),
    )
    builtin = _rule_id_for_pattern(key)
    ids = {builtin} if builtin in on else set()
    # A refusal key that is itself a rule id that is on always counts, so a custom
    # rule whose pattern spells that id cannot hide the rule's own stop and minimum.
    if key in on:
        ids.add(key)
    ids.update(r.id for r in edition_rules if r.id in on and key in (r.id, r.pattern))
    rules = st.get("user_added")
    for rule in rules if isinstance(rules, list) else ():
        if (
            isinstance(rule, dict)
            and rule.get("pattern") == key
            and isinstance(rule.get("id"), str)
            and _coerce_bool(rule.get("enabled", True), default=True)
        ):
            ids.add(rule["id"])
    # No rule resolved: *key* is a rule id itself (a git-publish tag, a floor id).
    return ids or {key}


def applies_under_yolo(key: str, *stops: str) -> bool:
    """Whether the rule *key* names applies under YOLO: its stop read now, or any of
    *stops* (one recorded earlier), is YOLO. Blocking, as :func:`rule_stop`."""
    return any(applies_in(stop, STOP_YOLO) for stop in (rule_stop(key), *stops))


def rule_stops_now() -> Callable[..., str]:
    """A lookup of each rule's stop as saved now, read once: ``lookup(key, shown=False)``.

    Blocking (one read of ``denied_commands.json``, one redaction of each rule key):
    an async caller runs it off the event loop, then hands the pure lookup to code
    on the loop. A read that fails reads every rule as YOLO, so no mode answers a
    card on it.

    An override card names its rule by the key as shown (redacted). With *shown*
    True the lookup maps a shown key back to every rule key that is shown that
    way, the strictest stop winning, and reads a shown key it cannot map as YOLO.
    """
    try:
        from kiro_crew.hooks import load_denied_commands_state
        from kiro_crew.security import builtin_denied_rules, edition_denied_rules

        state, edition = load_denied_commands_state(), tuple(edition_denied_rules())
        shown_as = _shown_rule_keys(state, edition, builtin_denied_rules())
    except Exception:
        return lambda _key, shown=False: STOP_YOLO

    def _lookup(key: str, shown: bool = False) -> str:
        if not shown:
            return stop_in_state(state, key, edition)
        keys = shown_as.get(key)
        if not keys:
            return STOP_YOLO
        stops = [stop_in_state(state, real, edition) for real in keys]
        return max(stops, key=lambda stop: _RANK.get(stop, _RANK[STOP_YOLO]))

    return _lookup


def _shown_rule_keys(state: Any, edition: Iterable[Any], builtins: Iterable[Any]) -> dict:
    """Each rule key as an override card shows it, mapped to the rule keys shown so.

    A card shows its key through the display redactors, and the coordinator's record
    through them again, so both forms map back. Only keys redaction changed are kept.
    """
    from kiro_crew.security.exfil import redact_exfiltration_urls
    from kiro_crew.security.redaction import redact_credentials

    def _shown(text: str) -> str:
        text, _ = redact_exfiltration_urls(text)
        text, _ = redact_credentials(text)
        return text

    rules = state.get("user_added") if isinstance(state, dict) else None
    # A list, never a set: a hand-edited pattern of another type (a list) is
    # skipped below, not hashed.
    rows = rules if isinstance(rules, list) else []
    keys: list[Any] = [r.get("pattern") for r in rows if isinstance(r, dict)]
    for rule in edition:
        keys += [getattr(rule, "id", None), getattr(rule, "pattern", None)]
    for row in builtins:
        if isinstance(row, dict):
            keys += [row.get("id"), row.get("pattern")]
    out: dict[str, set[str]] = {}
    for key in keys:
        if not isinstance(key, str) or not key:
            continue
        once = _shown(key)
        for form in {once, _shown(once)}:
            if form != key:
                out.setdefault(form, set()).add(key)
    return out


def rule_stop(key: str) -> str:
    """The stop of the rule *key* names, read from the keystone now.

    Blocking: it reads ``denied_commands.json``, so an async caller runs it off
    the event loop. A read that fails reads as YOLO, so no mode answers the card.
    """
    try:
        from kiro_crew.hooks import load_denied_commands_state
        from kiro_crew.security import edition_denied_rules

        return stop_in_state(load_denied_commands_state(), key, edition_denied_rules())
    except Exception:
        return STOP_YOLO
