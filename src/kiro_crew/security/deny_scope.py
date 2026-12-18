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
rule id or custom rule id. A rule on with no entry has its class's default stop
(:func:`default_stop`). A rule with no override card at all (a floor, a
self-guard key, a governance pin, an overlay pattern) has no stop: it refuses
flatly in every mode, and the scope is never read for it. Nor is it read for a
turn that is not the owner's own dashboard work (a cron, an app, a channel, a
Slack-linked chat, a teammate): those turns get no card and keep refusing.
"""

from __future__ import annotations

from collections.abc import Iterable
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

#: The default stop of a rule turned on with no stop of its own (the owner's
#: ruling, https://github.com/kirodotdev/KiroCrew/issues/50546): every mode but
#: YOLO shows its card.
DEFAULT_STOP_ORDINARY = STOP_TRUST
#: The default stop of a rule held for a person (:func:`held_for_a_person`).
DEFAULT_STOP_HELD = STOP_TRUST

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
    Each one reads its own entry or its default, and the strictest stop wins.
    """
    from kiro_crew.config.fields import _coerce_bool
    from kiro_crew.security.denied_rules import owner_enabled_rule_ids

    scope = scope_map(state)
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
    stops = [scope.get(i) or default_stop(key) for i in ids or {key}]
    return max(stops, key=lambda stop: _RANK.get(stop, _RANK[STOP_YOLO]))


def applies_under_yolo(key: str, *stops: str) -> bool:
    """Whether the rule *key* names applies under YOLO: its stop read now, or any of
    *stops* (one recorded earlier), is YOLO. Blocking, as :func:`rule_stop`."""
    return any(applies_in(stop, STOP_YOLO) for stop in (rule_stop(key), *stops))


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
