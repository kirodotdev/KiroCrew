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
    is_denied,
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


MARK = "\\`"
#: A description as an agent writes it: code marks, two of them right before a ``#``.
NOTE = f"see {MARK}#1{MARK} and {MARK}#2{MARK} in {MARK}a.py{MARK}, not \\$(pwd), it's done"


@pytest.mark.parametrize(
    "command",
    [
        f'gh pr create --title x --body "{NOTE}"',
        f'gh pr edit 3 --body="{NOTE}" --add-label bug',
        f'gh issue comment 3 -b "{NOTE}"',
        f'gh issue create --title "{NOTE}" --body y',
        f'git commit -m "{NOTE}" --no-edit',
        f'git commit -m"{NOTE}"',
        "git tag v1 --message 'see `#1` and `#2`'",
    ],
)
def test_hashes_in_the_text_of_a_message_get_one_more_reading(command):
    assert hash_readings.extra_readings(command) == (command.replace("`#", "`_"),)


@pytest.mark.parametrize(
    "command",
    [
        f'git commit -m "{NOTE}"; echo `a`#b',
        f'git commit -m "x" {MARK}#1{MARK} {MARK}#2{MARK}',
        f'git add . && git commit -m "{NOTE}"',
        f'gh pr create --body "{NOTE}" | sh',
        'bash -c "git commit -m \\"\\`#1\\` \\`#2\\`\\""',
        f'bash <<EOF\ngit commit -m "{NOTE}"\nEOF',
        f'gh pr create --body "{NOTE} `id`"',
        f'gh pr create --body "{NOTE} $(id)"',
        f'gh pr create --body "{NOTE} $X"',
        f'gh pr create --body "{NOTE}\r"',
        f'gh pr create --body "{NOTE}',
        "gh pr create --body $'`#1` `#2`'",
        f'git commit -m "{NOTE}"x',
        f"git commit -m \"{NOTE}\"'y'",
        # A backslash before the closing quote, which it does not escape.
        f'git commit -m "{NOTE} \\\\"{MARK}#3',
        f'git commit -m "{NOTE} \\\\"x{MARK}#3',
        "git commit -m 'see `#1` and `#2` \\'\\`#3",
        "git commit -m 'see `#1` and `#2` \\'x\\`#3",
        # A comment: the quotes behind it are its text, and the next line is a command.
        f"git commit -m x # -m '\n{NOTE}'",
        f'gh pr create --title x --body y # -b "\n{NOTE}"',
        f"git tag v1 -m x # --message='\n{NOTE}'",
        f'git commit #x\\\n -m "{NOTE}"',
        f'git commit -- -m "{NOTE}"',
        f'git commit -m --message "{NOTE}"',
        f'git commit -m "{MARK}#1{MARK}" --author "{MARK}#2{MARK}"',
        f'git commit -F "{NOTE}"',
        f'gh pr create --body-file "{NOTE}"',
        f'gh pr create --template "{NOTE}" --body y',
        f'git -c alias.x="{NOTE}" commit -m y',
        f'docker run -m "{NOTE}"',
    ],
)
def test_hashes_anywhere_else_keep_every_reading(command):
    assert len(hash_readings.extra_readings(command)) > 2


def test_a_hash_after_a_message_still_hides_no_command():
    """The message's own hashes are text; the one behind it stays in doubt with them."""
    command = f'git commit -m "{NOTE}"; echo `true`#b; echo next'
    assert any(_sees_next(text) for text in hash_readings.extra_readings(command))


@pytest.mark.parametrize(
    "first", ["git commit -m x # -m '", "gh pr create --body y # -b '", "git tag v1 # --message='"]
)
def test_a_command_behind_a_commented_quote_is_still_refused(first):
    """Only the reading with the first ``#`` a comment and the second one text shows it."""
    command = f"{first}\n(:)#\"\necho a\\ #b; kirocrew restart\n# '"
    assert is_denied(command, denied_regexes=[]) is not None
    assert is_denied(command.replace("kirocrew restart", "echo b"), denied_regexes=[]) is None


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


def _gate_over(*matching):
    """The wrapper over a judge whose extra text matches the rules *matching*, in that order.

    Like ``is_denied``, it asks a ``_DenyWaiver`` about each and refuses with the first
    one that does not step aside.
    """

    def judge(text, waived=frozenset()):
        if text == COMMAND:
            return None
        waive = deny_gate._DenyWaiver(text, waived)
        return next((_reason(key) for key in matching if not waive(key)), None)

    return deny_gate._reading_hashes_as_text(judge)


def test_a_rule_no_override_lifts_is_added():
    gate, _ = _gate(lambda waived: _reason(deny_gate._DEPTH_REFUSAL))
    assert gate(COMMAND) == hash_readings.REFUSAL


def test_a_rule_an_owner_could_waive_adds_nothing_and_the_first_reading_is_untouched():
    calls = []

    def judge(text, waived=frozenset()):
        waive = deny_gate._DenyWaiver(text, waived)
        calls.append((text, waived, deny_gate._AUDIT_MUTED.get(), waive("echo-rule")))
        return None

    caller = frozenset({"other"})
    assert deny_gate._reading_hashes_as_text(judge)(COMMAND, waived=caller) is None
    written = [(waived, muted, lifted) for text, waived, muted, lifted in calls if text == COMMAND]
    assert written == [(caller, False, False)]
    assert all(muted and lifted for text, _, muted, lifted in calls if text != COMMAND)
    assert calls[-1][0] == COMMAND


#: More rules an owner could waive than a search that steps past them one by one would try.
MANY = tuple(f"waivable-{n}" for n in range(200))


@pytest.mark.parametrize("ahead", [1, 9, len(MANY)])
def test_a_pinned_rule_behind_any_number_of_waivable_ones_is_added(monkeypatch, ahead):
    _pins(monkeypatch, "pinned-rule")
    assert _gate_over(*MANY[:ahead], "pinned-rule")(COMMAND) == hash_readings.REFUSAL


@pytest.mark.parametrize("place", [0, 10, 20], ids=["first", "middle", "last"])
def test_a_pinned_rule_is_added_wherever_it_stands(monkeypatch, place):
    _pins(monkeypatch, "pinned-rule")
    matching = [*MANY[:20]]
    matching.insert(place, "pinned-rule")
    assert _gate_over(*matching)(COMMAND) == hash_readings.REFUSAL


def test_any_number_of_rules_with_none_pinned_adds_nothing(monkeypatch):
    _pins(monkeypatch, "another-rule")
    assert _gate_over(*MANY)(COMMAND) is None


def test_with_the_pins_unreadable_no_rule_steps_aside(monkeypatch):
    _pins(monkeypatch, None)
    assert _gate_over("waivable-0")(COMMAND) == hash_readings.REFUSAL
    assert _gate_over(*MANY)(COMMAND, waived=frozenset(MANY)) is None


def test_an_audit_that_cannot_be_written_hides_no_pinned_rule(monkeypatch):
    """Nothing is granted on an extra text, so the answer does not hang on the audit."""
    _pins(monkeypatch, "pinned-rule")
    monkeypatch.setattr(deny_gate, "_emit_deny_exception_event", lambda *_: False)
    assert _gate_over("waivable-0", "pinned-rule")(COMMAND) == hash_readings.REFUSAL
    assert _gate_over("waivable-0")(COMMAND) is None


def test_a_command_already_refused_keeps_its_own_refusal():
    def judge(text, waived=frozenset()):
        return "first" if text == COMMAND else _reason(deny_gate._DEPTH_REFUSAL)

    assert deny_gate._reading_hashes_as_text(judge)(COMMAND) == "first"


def test_an_extra_reading_nested_too_deep_is_refused_before_any_judging():
    gate, calls = _gate(lambda waived: None)
    deep = "echo $(" * 40 + "echo x" + ")" * 40
    assert deny_gate._DEPTH_REFUSAL in gate("echo a\\ \\\n#; " + deep)
    assert calls == []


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
    assert _gate_over(*front, "echo-rule")(COMMAND) == hash_readings.REFUSAL


def test_another_profiles_pin_is_not_added(monkeypatch):
    rule = next(
        r for r in denied_rules.BUILTIN_DENIED_RULES if not deny_waiver.deny_key_is_self_guard(r.id)
    )
    monkeypatch.setattr(governance_profiles, "all_profile_pinned_commands", lambda: (rule.pattern,))
    assert _gate_over(rule.id)(COMMAND) is None


@pytest.mark.parametrize("pinned", ["another-rule", None], ids=["pins-read", "pins-unreadable"])
def test_a_waived_command_still_runs(monkeypatch, pinned):
    _pins(monkeypatch, pinned)
    assert _gate_over("echo-rule")(COMMAND, waived=frozenset({"echo-rule"})) is None


@pytest.mark.parametrize(
    "pinned, added",
    [("another-rule", None), (None, hash_readings.REFUSAL)],
    ids=["pins-read", "pins-unreadable"],
)
def test_an_unwaived_rule_that_is_not_pinned(monkeypatch, pinned, added):
    _pins(monkeypatch, pinned)
    assert _gate_over("echo-rule")(COMMAND) == added


def test_the_real_judge_refuses_by_an_unliftable_rule_only_an_extra_reading_sees():
    command = r"echo a\ #b; aws configure export-credentials"
    assert deny_gate.is_denied.__wrapped__(command) is None
    assert deny_gate.is_denied(command) == hash_readings.REFUSAL


def test_the_deciders_are_wrapped():
    for decider in (deny_gate.is_denied, exfil_bash.audit_bash_exfiltration):
        assert hasattr(decider, "__wrapped__")
