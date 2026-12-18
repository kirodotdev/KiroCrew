"""The ``hash_readings`` wrapper of :func:`deny_gate.is_denied`.

Also refuses a command when an extra reading of its ``#`` text is refused by a rule no
override lifts. Split out of ``deny_gate.py`` for the file-size cap; ``deny_gate`` still
exposes both names, and the gate's own names are read from it when called, so a test
patch on ``deny_gate`` reaches this wrapper.
"""

from __future__ import annotations

import functools


def _submodule(name: str):  # type: ignore[no-untyped-def]
    """The package resolver, read when called: ``deny_gate`` imports this module first."""
    from . import _submodule as resolve

    return resolve(name)


#: The most waivable rules one extra text is judged past; then it adds nothing.
_HASH_READING_KEYS = 8


def _refused_for_good(judge, text: str, args: tuple, kwargs: dict) -> bool:  # type: ignore[type-arg,no-untyped-def]
    """Whether *judge* refuses *text* by a rule no override lifts.

    A rule an owner could waive is stepped past and the text judged again, so it
    never counts. A key that comes back (its waiver did not take) ends the search.
    """
    waivers = _submodule("deny_waiver")
    lifted: set[str] = set()
    while len(lifted) <= _HASH_READING_KEYS:
        reason = judge(text, *args, **{**kwargs, "waived": frozenset(lifted)})
        if reason is None:
            return False
        key = waivers.deny_reason_key(reason)
        if key is None or waivers.deny_key_is_self_guard(key):
            return True
        if key in lifted:
            return False
        lifted.add(key)
    return False


def _reading_hashes_as_text(judge):  # type: ignore[no-untyped-def]
    """Also refuse a command that a ``hash_readings`` text of it is refused for good.

    The extra texts are judged first and silently, so only the added refusal or the
    command as written records anything. Only a refusal no override lifts counts, and
    only for a command the reading as written allows; a refused one keeps its own.
    """

    @functools.wraps(judge)
    def run(tool_name: str, *args, **kwargs):  # type: ignore[no-untyped-def]
        # Without a ``#`` there is no extra text, and the module stays unloaded.
        if "#" not in tool_name:
            return judge(tool_name, *args, **kwargs)
        hashes = _submodule("hash_readings")
        texts = hashes.extra_readings(tool_name)
        # The depth cap holds for every text, before a floor walks the command.
        gate = _submodule("deny_gate")
        if any(map(gate._nested_past_cap, texts)):
            gate._emit_deny_event(tool_name, gate._DEPTH_REFUSAL, tool_name.lower())
            rules = _submodule("denied_rules")
            return rules._deny_reason(gate._DEPTH_REFUSAL, None, note_override=gate._DEPTH_NOTE)
        muted = gate._AUDIT_MUTED.set(True)
        try:
            added = any(_refused_for_good(judge, text, args, kwargs) for text in texts) and (
                judge(tool_name, *args, **kwargs) is None
            )
        finally:
            gate._AUDIT_MUTED.reset(muted)
        if not added:
            return judge(tool_name, *args, **kwargs)
        key = "comment-or-text-reading"
        gate._emit_deny_event(tool_name, key, tool_name, rule=key, component="deny-gate")
        return hashes.REFUSAL

    return run
