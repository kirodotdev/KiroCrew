"""A ``#`` that may be a comment or part of a word is judged both ways."""

from __future__ import annotations

import random

import pytest

from kiro_crew.acp import batch_guard
from kiro_crew.security import (
    deny_gate,
    deny_waiver,
    exfil_bash,
    hash_readings,
    readonly_bash,
    soft_confirm,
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
    ["echo a #b", "echo a#b", "# note", "echo a \\\n b", 'echo "`# it\'s here\necho next`"'],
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
    """Every decider keeps a refusal or a yes the command as written already got."""
    refuses = hash_readings.also_refused(lambda text: "first" if text == command else None)
    gate = deny_gate._reading_hashes_as_text(lambda text, **_: "first" if text == command else None)
    says_yes = hash_readings.also_true(lambda text: text == command)
    assert refuses(command) == "first"
    assert gate(command) == "first"
    assert says_yes(command)


@pytest.mark.parametrize("command", DOUBTFUL)
def test_an_extra_reading_can_add_a_refusal_or_a_yes(command):
    refuses = hash_readings.also_refused(lambda text: "seen" if _sees_next(text) else None)
    gate = deny_gate._reading_hashes_as_text(lambda text, **_: "seen" if _sees_next(text) else None)
    assert refuses(command)
    assert gate(command)
    assert hash_readings.also_true(_sees_next)(command)


def test_a_waived_rule_stays_waived_in_the_second_reading():
    rules = {"extra_patterns": ["*echo keep*"]}
    command = r"echo keep; echo a\ #b"
    key = deny_waiver.deny_reason_key(deny_gate.is_denied(command, **rules))
    assert deny_gate.is_denied(command, waived=frozenset({key}), **rules) is None


def test_the_second_reading_gets_only_the_waivers_the_first_one_used():
    seen = {}

    def judge(text, waived=frozenset()):
        seen[text] = waived

    command = r"echo a\ #b; echo next"
    deny_gate._reading_hashes_as_text(judge)(command, waived=frozenset({"key"}))
    assert [waived for text, waived in seen.items() if text != command] == [frozenset()]


def test_the_deciders_are_wrapped():
    for decider in (
        deny_gate.is_denied,
        exfil_bash.audit_bash_exfiltration,
        readonly_bash.may_write_through_git_flag,
    ):
        assert decider.__wrapped__


def test_the_added_answer_names_no_rule_key():
    assert deny_waiver.deny_reason_key(hash_readings.REFUSAL) is None


def test_an_added_card_hit_keeps_the_first_hits_and_grants_nothing(monkeypatch):
    first, added = soft_confirm.catalog().rows[:2]

    def match(text, depth):
        row = added if _sees_next(text) else first
        return [soft_confirm.Hit(row, ("echo",), ("echo",))]

    monkeypatch.setattr(soft_confirm, "_match", match)
    command = r"echo a\ #b; echo next"
    rows = soft_confirm._extra_rows(command, tuple(match("echo", 0)))
    assert [(hit.row.id, hit.exact, hit.grants) for hit in rows] == [(added.id, (), False)]


def test_a_second_command_of_the_same_row_is_still_added(monkeypatch):
    row = soft_confirm.catalog().rows[0]

    def match(text, depth):
        words = ("echo", "two") if "_" in text else ("echo", "one")
        return [soft_confirm.Hit(row, ("echo",), words)]

    monkeypatch.setattr(soft_confirm, "_match", match)
    rows = soft_confirm._extra_rows(r"echo a\ #b", tuple(match("echo", 0)))
    assert [hit.grants for hit in rows] == [False]


def test_a_failed_extra_reading_adds_no_card_hit(monkeypatch):
    def match(text, depth):
        raise ValueError("unreadable")

    monkeypatch.setattr(soft_confirm, "_match", match)
    assert soft_confirm._extra_rows(r"echo a\ #b", ()) == ()


def test_the_judged_call_is_a_write_when_any_reading_writes(monkeypatch):
    class Event:
        pass

    command = r"echo a\ #b; echo next"
    monkeypatch.setattr(batch_guard, "_is_shell_call", lambda event: True)
    monkeypatch.setattr(batch_guard, "_command_of", lambda event: command)
    monkeypatch.setattr(batch_guard, "classify", lambda event, extra: batch_guard.READ)
    monkeypatch.setattr(
        batch_guard,
        "classify_command",
        lambda text, extra: batch_guard.WRITE if _sees_next(text) else batch_guard.READ,
    )
    assert batch_guard._approval_class(Event(), ()) == batch_guard.WRITE

    read = []
    command = "echo " + "a" * batch_guard.MAX_CLASSIFIED_COMMAND_CHARS * 2
    monkeypatch.setattr(batch_guard, "extra_readings", lambda text: read.append(len(text)) or ())
    batch_guard._approval_class(Event(), ())
    assert read == [batch_guard.MAX_CLASSIFIED_COMMAND_CHARS]


@pytest.mark.asyncio
async def test_a_card_for_an_added_hit_offers_no_lasting_choice(monkeypatch):
    row = soft_confirm.catalog().rows[0]

    async def held(event, allowed=frozenset()):
        return soft_confirm.Hit(row, ("echo",), (), grants=False)

    monkeypatch.setattr(soft_confirm, "_held_hit", held)
    labels = await soft_confirm.tier_labels(object())
    assert labels == {"soft_confirm": row.id, "soft_confirm_once": "1"}
