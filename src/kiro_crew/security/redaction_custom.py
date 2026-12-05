"""Owner-defined redaction rules: built-in email and phone types plus literal terms.

The owner lists rules under ``security.redaction_rules`` in ``config.json``::

    {"security": {"redaction_rules": [
        {"type": "email"},
        {"type": "phone"},
        {"type": "term", "value": "Project Falcon"}
    ]}}

``DefaultCredentialPolicy.redact`` runs :func:`apply` after the credential pass, so every
caller of ``redact_via_context`` is covered by one site. This module never changes the
credential pass: a malformed rule list is ignored (fail-safe), never raised.

Every pattern is bounded: quantifiers have fixed caps and none is nested, so the scan is
linear in the input times a small constant. There is no user-supplied regex; a literal
term is escaped. A match is replaced with ``[REDACTED: <type>]``, a tag that differs from
the credential tags so credential counters stay exact.
"""

from __future__ import annotations

import functools
import logging
import re
from typing import Callable, NamedTuple

logger = logging.getLogger("kiro_crew.security.redaction_custom")

_MAX_RULES = 256
_MAX_TERM_CHARS = 256
_TYPES = ("email", "phone", "term")

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,24}")
_PHONE = re.compile(
    r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})[ .-]?\d{3,4}[ .-]?\d{3,4}(?!\d)"
)

_warned: set[str] = set()


class Rule(NamedTuple):
    kind: str
    pattern: "re.Pattern[str]"
    guard: "Callable[[str], bool] | None" = None


def _phone_ok(match: str) -> bool:
    """7+ digits; a bare digit run (an order or account number) needs 10+."""
    digits = sum(c.isdigit() for c in match)
    if any(c in match for c in " .-()+"):
        return digits >= 7
    return digits >= 10


def _warn_once(key: str, message: str) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message)


def _normalize(rules: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(rules, (list, tuple)):
        return ()
    out: list[tuple[str, str]] = []
    for raw in rules[:_MAX_RULES]:
        kind = raw.get("type") if isinstance(raw, dict) else None
        if kind not in _TYPES:
            _warn_once(f"type:{kind!r}", f"security.redaction_rules: ignoring rule type {kind!r}")
            continue
        if kind == "term":
            value = raw.get("value")
            if not isinstance(value, str) or not value.strip() or len(value) > _MAX_TERM_CHARS:
                _warn_once("term", "security.redaction_rules: ignoring an empty or oversized term")
                continue
            out.append((kind, value))
        else:
            out.append((kind, ""))
    return tuple(out)


@functools.lru_cache(maxsize=8)
def _compile(norm: tuple[tuple[str, str], ...]) -> tuple[Rule, ...]:
    rules: list[Rule] = []
    if ("email", "") in norm:
        rules.append(Rule("email", _EMAIL))
    if ("phone", "") in norm:
        rules.append(Rule("phone", _PHONE, _phone_ok))
    terms = sorted({v for k, v in norm if k == "term"}, key=len, reverse=True)
    if terms:
        pattern = "|".join(re.escape(t) for t in terms)
        rules.append(Rule("term", re.compile(pattern, re.IGNORECASE)))
    return tuple(rules)


def compile_rules(rules: object) -> tuple[Rule, ...]:
    """Return the compiled rules for *rules*; malformed input yields fewer rules, never raises."""
    try:
        return _compile(_normalize(rules))
    except Exception:  # fail-safe: a bad rule list must never break redaction
        logger.warning("security.redaction_rules: ignored (could not compile)")
        return ()


def apply(text: str, rules: object) -> tuple[str, int]:
    """Mask every match of *rules* in *text*; return ``(masked_text, replacements)``."""
    compiled = compile_rules(rules)
    if not compiled or not text:
        return text, 0
    total = 0
    for rule in compiled:
        if rule.kind == "email" and "@" not in text:
            continue
        tag = f"[REDACTED: {rule.kind}]"
        hits = 0

        def _sub(m: "re.Match[str]", rule: Rule = rule, tag: str = tag) -> str:
            nonlocal hits
            if rule.guard is not None and not rule.guard(m.group(0)):
                return m.group(0)
            hits += 1
            return tag

        text = rule.pattern.sub(_sub, text)
        total += hits
    return text, total
