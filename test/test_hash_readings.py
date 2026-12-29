"""A ``#`` that may be a comment or part of a word is judged both ways."""

from __future__ import annotations

import random

import pytest

from kiro_crew import platform_compat
from kiro_crew.platform import governance_profiles
from kiro_crew.platform.security_authority import PolicyAuthority
from kiro_crew.security import (
    denied_rules,
    deny_gate,
    deny_waiver,
    exfil_bash,
    hash_readings,
)
from kiro_crew.security.shell_commands import read_commands

DOUBTFUL = [
    r"echo a\ #b; echo next",
    "echo a\\\t#b; echo next",
    r"echo a\;#b; echo next",
    "echo a\\ \\\n#b; echo next",
    "echo $(true)#b; echo next",
    "echo `#x`; echo next",
    "echo `true`#b; echo next",
    "echo $((1))#b; echo next",
    "echo <(true)#b; echo next",
    "echo `: \\`#'\necho next\n` # '",
    "echo `: a\\\\\\ #'`\necho next\n# '",
]


def _sees_next(command: str) -> bool:
    return any([w.raw for w in c.argv] == ["echo", "next"] for c in read_commands(command))


@pytest.mark.parametrize("command", DOUBTFUL)
def test_some_reading_reaches_the_next_command(command):
    texts = (command, *hash_readings.extra_readings(command))
    assert any(_sees_next(text) for text in texts)


@pytest.mark.parametrize(
    "command",
    [
        "echo a #b",
        "echo a#b",
        "# note",
        "echo a \\\n b",
        "echo a \\\n# note",
        "\\\n# note",
        'echo "`# it\'s here\necho next`"',
    ],
)
def test_a_plain_hash_is_read_once(command):
    assert hash_readings.extra_readings(command) == ()


def test_a_hash_after_an_earlier_line_stays_in_doubt():
    assert hash_readings.extra_readings('cat <<"E"\n`\nE\necho `true`#; echo next')


def test_an_extra_reading_changes_only_hashes_and_the_readings_are_bounded():
    pieces = ["a", " ", "\\", "#", ")", "`", "\n", "'", '"', ";", "$("]
    rng = random.Random(7)
    for _ in range(2000):
        command = "".join(rng.choice(pieces) for _ in range(rng.randrange(1, 40)))
        texts = hash_readings.extra_readings(command)
        assert len(texts) <= hash_readings._SINGLES + 1
        for text in texts:
            assert len(text) == len(command)
            assert all(x == y or (x, y) == ("#", "_") for x, y in zip(command, text))


@pytest.mark.parametrize("command", DOUBTFUL)
def test_what_the_first_reading_answers_is_never_taken_back(command):
    """A refusal the command as written already got is kept."""
    refuses = hash_readings.also_refused(lambda text: "first" if text == command else None)
    gate = deny_gate._reading_hashes_as_text(lambda text, **_: "first" if text == command else None)
    assert refuses(command) == "first"
    assert gate(command) == "first"


@pytest.mark.parametrize("command", DOUBTFUL)
def test_an_extra_reading_can_add_a_refusal(command):
    refuses = hash_readings.also_refused(lambda text: "seen" if _sees_next(text) else None)
    gate = deny_gate._reading_hashes_as_text(lambda text, **_: "seen" if _sees_next(text) else None)
    assert refuses(command)
    assert gate(command)


COMMAND = r"echo a\ #b; echo next"


def _reason(key: str) -> str:
    return deny_waiver.DENY_REASON_PREFIX + key


def _gate(answer):
    """The wrapper over a judge that answers *answer(waived)* for the text it alone sees."""
    calls = []

    def judge(text, waived=frozenset()):
        calls.append((text, waived, deny_gate._AUDIT_MUTED.get()))
        return answer(waived) if text != COMMAND else None

    return deny_gate._reading_hashes_as_text(judge), calls


def test_a_rule_no_override_lifts_is_added():
    gate, _ = _gate(lambda waived: _reason(deny_gate._DEPTH_REFUSAL))
    assert gate(COMMAND) == hash_readings.REFUSAL


def test_a_rule_an_owner_could_waive_adds_nothing_and_the_first_reading_is_untouched():
    gate, calls = _gate(lambda waived: None if waived else _reason("echo-rule"))
    caller = frozenset({"other"})
    assert gate(COMMAND, waived=caller) is None
    written = [(waived, muted) for text, waived, muted in calls if text == COMMAND]
    assert written == [(caller, False)]
    assert all(muted for text, _, muted in calls if text != COMMAND)
    assert calls[-1][0] == COMMAND


def test_a_rule_behind_a_waivable_one_is_still_added():
    hard = _reason(deny_gate._DEPTH_REFUSAL)
    gate, _ = _gate(lambda waived: hard if waived else _reason("echo-rule"))
    assert gate(COMMAND) == hash_readings.REFUSAL


def test_a_command_already_refused_keeps_its_own_refusal():
    def judge(text, waived=frozenset()):
        return "first" if text == COMMAND else _reason(deny_gate._DEPTH_REFUSAL)

    assert deny_gate._reading_hashes_as_text(judge)(COMMAND) == "first"


def test_an_extra_reading_nested_too_deep_is_refused_before_any_judging():
    gate, calls = _gate(lambda waived: None)
    deep = "echo $(" * 40 + "echo x" + ")" * 40
    assert deny_gate._DEPTH_REFUSAL in gate("echo a\\ \\\n#; " + deep)
    assert calls == []


@pytest.mark.parametrize(
    "answer, most",
    [
        (lambda waived: _reason("echo-rule"), 2),
        (lambda waived: _reason(f"echo-rule-{len(waived)}"), deny_gate._HASH_READING_KEYS + 1),
    ],
    ids=["a-key-comes-back", "too-many-keys"],
)
def test_the_search_for_an_unliftable_rule_ends(answer, most):
    gate, calls = _gate(answer)
    assert gate(COMMAND) is None
    extras = [text for text, _, _ in calls if text != COMMAND]
    assert len(extras) <= most * len(hash_readings.extra_readings(COMMAND))


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "script-block"])
def test_a_waived_rule_stays_waived(monkeypatch, windows):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    rules = {"extra_patterns": ["*echo keep*"]}
    command = r'&{echo keep}; echo "a\ #b"'
    key = deny_waiver.deny_reason_key(deny_gate.is_denied(command, **rules))
    assert deny_gate.is_denied(command, waived=frozenset({key}), **rules) is None


def _pins(monkeypatch, *ids):
    def read():
        if None in ids:
            raise RuntimeError("unreadable")
        return set(ids)

    monkeypatch.setattr(denied_rules, "pinned_builtin_command_ids", read)


@pytest.mark.parametrize("held_by", ["ceiling", "authority"])
@pytest.mark.parametrize("front", [(), ("other-rule",)], ids=["alone", "behind-a-waivable-one"])
def test_a_pinned_rule_is_added(monkeypatch, front, held_by):
    if held_by == "ceiling":
        _pins(monkeypatch, "echo-rule")
    else:
        monkeypatch.setattr(
            PolicyAuthority, "effective_patterns", lambda self, extra=(): ("echo-rule",)
        )
    keys = [*front, "echo-rule"]
    gate, _ = _gate(lambda waived: next((_reason(k) for k in keys if k not in waived), None))
    assert gate(COMMAND) == hash_readings.REFUSAL


def test_another_profiles_pin_is_not_added(monkeypatch):
    rule = next(
        r for r in denied_rules.BUILTIN_DENIED_RULES if not deny_waiver.deny_key_is_self_guard(r.id)
    )
    monkeypatch.setattr(governance_profiles, "all_profile_pinned_commands", lambda: (rule.pattern,))
    gate, _ = _gate(lambda waived: None if rule.id in waived else _reason(rule.id))
    assert gate(COMMAND) is None


@pytest.mark.parametrize("pinned", ["another-rule", None], ids=["pins-read", "pins-unreadable"])
def test_a_waived_command_still_runs(monkeypatch, pinned):
    _pins(monkeypatch, pinned)
    gate, _ = _gate(lambda waived: None if "echo-rule" in waived else _reason("echo-rule"))
    assert gate(COMMAND, waived=frozenset({"echo-rule"})) is None


@pytest.mark.parametrize(
    "pinned, added",
    [("another-rule", None), (None, hash_readings.REFUSAL)],
    ids=["pins-read", "pins-unreadable"],
)
def test_an_unwaived_rule_that_is_not_pinned(monkeypatch, pinned, added):
    _pins(monkeypatch, pinned)
    gate, _ = _gate(lambda waived: None if "echo-rule" in waived else _reason("echo-rule"))
    assert gate(COMMAND) == added


def test_the_deciders_are_wrapped():
    for decider in (deny_gate.is_denied, exfil_bash.audit_bash_exfiltration):
        assert hasattr(decider, "__wrapped__")
