"""With Runtime Fabric on a metric label is cleaned once while the process runs
(``metrics/schema_fabric.py``), and every answer is the one a fresh cleaning gives."""

import base64

import pytest

from kiro_crew.metrics import schema, schema_fabric
from kiro_crew.security import exfil
from kiro_crew.testing import synthetic_credentials as synthetic

HOST = "tenant.example"
#: A link the query check flags, unless the platform trusts its host.
LINK = f"https://{HOST}/p?d=" + "YWFh" * 10


class _Word(str):
    """A label of a type of its own, as a member of a ``str`` enum is."""


PLAIN = {
    "a word": "context_block",
    "nothing": "",
    "a model's name": "vendor.model-4.6",
    "words": "End of turn: done",
    "a trace id": "abcdef0123456789abcdef0123456789",
}
CHANGED = {
    "a credential": synthetic.github_classic(),
    "a credential of a type of its own": _Word(synthetic.github_classic()),
    "a credential in words": f"the key is {synthetic.SAMPLE_SLACK_BOT_TOKEN}",
    "an encoded credential": base64.b64encode(b"password=hunter2 and more").decode("ascii"),
    "a password": "password: hunter2",
    "a key in hex": "ab" * 20,
    "a value that reads as random": "abcdefghijklmnopqrstuvw",
    "a label over the length": "hello_world_" * 15,
}
#: Unchanged, with a character beyond the plain ones.
OTHER = {
    "a link": f"https://{HOST}/p?d=hello",
    "a path": "vendor/model",
    "quotes": 'say "hi"',
    "an escape": "a\\u0062c",
    "a line break": "one\ntwo",
    "another script": "\u65e5\u672c\u8a9e",
    "the redactor's own mark": "[REDACTED]",
}


def _cases(*tables):
    rows = [row for table in tables for row in table.items()]
    return pytest.mark.parametrize("label", [v for _, v in rows], ids=[k for k, _ in rows])


@pytest.fixture
def asked(monkeypatch):
    """Every label the redactor was asked about, in order."""
    labels = []
    real = schema.redact

    def redact(value):
        labels.append(value)
        return real(value)

    monkeypatch.setattr(schema, "redact", redact)
    return labels


@_cases(PLAIN)
def test_an_unchanged_plain_label_is_cleaned_once(runtime_fabric_on, asked, label):
    for _ in range(3):
        assert schema.validate_attrs({"kind": label, "n": 3}) == {"kind": label, "n": 3}
    assert asked == [label]


@_cases(PLAIN)
def test_with_the_switch_off_it_is_cleaned_at_every_count(runtime_fabric_off, asked, label):
    for _ in range(3):
        assert schema.validate_attrs({"kind": label, "n": 3}) == {"kind": label, "n": 3}
    assert asked == [label] * 3


@_cases(CHANGED)
def test_a_changed_label_is_cleaned_at_every_count_and_kept_nowhere(
    runtime_fabric_on, asked, label
):
    first = schema.validate_attrs({"kind": label})
    assert first != {"kind": label}
    assert schema.validate_attrs({"kind": label}) == first
    assert asked == [label, label]
    assert not schema_fabric._UNCHANGED


def test_a_kept_label_says_nothing_of_the_same_letters_in_capitals(runtime_fabric_on):
    # The second has twice as many different characters, so it reads as random.
    assert schema.validate_attrs({"kind": "abcdefghijkl" * 2}) == {"kind": "abcdefghijkl" * 2}
    assert schema.validate_attrs({"kind": "abcdefghijklABCDEFGHIJKL"}) == {"kind": "[REDACTED]"}


@_cases(OTHER)
def test_a_label_that_is_more_than_plain_words_is_cleaned_at_every_count(
    runtime_fabric_on, asked, label
):
    for _ in range(2):
        assert schema.validate_attrs({"kind": label}) == {"kind": label}
    assert asked == [label, label]


def test_a_link_follows_the_hosts_the_platform_trusts_now(runtime_fabric_on, monkeypatch):
    trusted = {HOST}
    monkeypatch.setattr(exfil, "_exempt_exact_hosts", lambda: frozenset(trusted))
    assert schema.validate_attrs({"link": LINK}) == {"link": LINK}
    trusted.clear()
    assert schema.validate_attrs({"link": LINK}) == {"link": "[REDACTED]"}


@_cases(PLAIN, CHANGED, OTHER)
def test_every_answer_is_the_one_a_fresh_cleaning_gives(runtime_fabric_on, label):
    fresh = schema.redact(label)
    for _ in range(3):
        assert schema.validate_attrs({"kind": label}) == {"kind": fresh}


def test_the_kept_labels_are_bounded(runtime_fabric_on, asked, monkeypatch):
    monkeypatch.setattr(schema_fabric, "UNCHANGED_MAX", 4)
    for n in range(11):
        schema.validate_attrs({"kind": f"label_{n}"})
        assert len(schema_fabric._UNCHANGED) <= 4
    # The table starts over when it is full, so the newest words are in it.
    asked.clear()
    schema.validate_attrs({"kind": "label_10"})
    assert asked == []


def test_the_number_of_attributes_is_capped(runtime_fabric_on):
    with pytest.raises(ValueError, match="exceeds maximum"):
        schema.validate_attrs({f"key_{n}": "v" for n in range(schema.MAX_ATTR_COUNT + 1)})
