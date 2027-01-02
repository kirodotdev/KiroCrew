"""A vendor key with no marker in it, wherever it stands in live output.

The rule table carries the project-scoped and vendor-scoped keys and the older
fixed-marker one, so a key that is only the prefix and one run reached every output
surface as written. ``credential_patterns.SK_VENDOR_TOKEN`` is already the project's
spelling of that shape, and ``RULE_TIERS`` already tiers its label a secret; the live
table is what had no row for it.

Every made-up token here is built at run time from pieces, so no line of this file
holds a token shape, and none of them is a real credential.

The two neighbouring shapes are pinned here as well, because both read as a gap from
the outside and neither is one: a forge token is known by the check digits of its own
body, so one built without them is not that token at all; and a cloud key ID is an
identifier the table deliberately keeps visible, because it is the anchor the paired
secret is found by.
"""

from __future__ import annotations

import pytest

from kiro_crew import security
from kiro_crew.credential_patterns import RULE_TIERS, SK_VENDOR_TOKEN
from kiro_crew.testing.synthetic_credentials import ALNUM, aws_secret, github_classic, synth

#: Built from pieces: the prefix never appears whole in this file.
_VENDOR_PREFIX = "sk" + "-"
_CLOUD_PREFIX = "AK" + "IA"
_UPPER_DIGITS = "".join(c for c in ALNUM if not c.islower())


def vendor_key(length: int = 48, seed: int = 5) -> str:
    """A made-up vendor key: the prefix and one run, no marker inside it."""
    return _VENDOR_PREFIX + synth(length, ALNUM, seed)


def cloud_key_id(seed: int = 7) -> str:
    """A made-up cloud access key ID."""
    return _CLOUD_PREFIX + synth(16, _UPPER_DIGITS, seed)


def placings(token: str) -> dict[str, str]:
    """One token written the ways live output writes it."""
    return {
        "alone": token,
        "mid-sentence": f"the key is {token} and the run carried on",
        "json": '{"note": "' + token + '", "n": 1}',
        "url": f"https://example.invalid/fetch?key={token}",
        "line-start": f"{token} was read from the file",
        "line-end": f"the file held {token}",
        "parenthesised": f"({token}).",
        "after-a-newline": f"first line\n{token}\nlast line",
    }


# ── The gap ──


@pytest.mark.parametrize("where", sorted(placings(vendor_key())))
def test_a_vendor_key_with_no_marker_is_hidden_wherever_it_stands(where: str) -> None:
    token = vendor_key()
    text = placings(token)[where]
    cleaned = security.redact(text)
    assert token not in cleaned, where
    assert token[len(_VENDOR_PREFIX) :] not in cleaned, where


@pytest.mark.parametrize("length", [20, 21, 32, 48, 64])
def test_a_vendor_key_is_hidden_at_every_issued_length(length: int) -> None:
    token = vendor_key(length)
    assert token not in security.redact(f"key {token} end")


def test_a_vendor_key_split_over_two_output_chunks_is_hidden() -> None:
    """A stream holds the run until it is whole, so neither half is emitted raw."""
    token = vendor_key()
    cut = len(token) // 2
    stream = security.StreamRedactor()
    out = stream.feed("before " + token[:cut])
    out += stream.feed(token[cut:] + " after")
    out += stream.flush()
    assert token not in out
    assert token[len(_VENDOR_PREFIX) :] not in out


def test_a_vendor_key_at_the_end_of_a_stream_is_hidden_by_the_flush() -> None:
    token = vendor_key()
    cut = len(token) // 2
    stream = security.StreamRedactor()
    out = stream.feed("before " + token[:cut]) + stream.feed(token[cut:]) + stream.flush()
    assert token not in out


def _marked(token: str, marks: str) -> dict[str, str]:
    """One token between equal runs of underscores, as chat markup writes italics and bold."""
    inside = f"{marks}{token}{marks}"
    return {
        "alone": inside,
        "in-a-sentence": f"the key is {inside} and the run carried on",
        "text-start": f"{inside} was read",
        "text-end": f"the file held {inside}",
        "punctuation": f"({inside}).",
    }


_MARKS = ["_", "__", "___"]


@pytest.mark.parametrize("marks", _MARKS)
@pytest.mark.parametrize("where", sorted(_marked("x", "_")))
def test_a_key_between_marks_is_hidden_and_its_marks_stay(where: str, marks: str) -> None:
    token = vendor_key()
    text = _marked(token, marks)[where]
    assert security.redact(text) == text.replace(token, "[REDACTED: credential]")


@pytest.mark.parametrize("length", [48, 255, 256])
@pytest.mark.parametrize("marks", _MARKS)
def test_a_key_between_marks_is_hidden_at_every_two_chunk_split(marks: str, length: int) -> None:
    token = vendor_key(length)
    for text in (f"see {marks}{token}{marks} now", f"{marks}{token}{marks}"):
        for cut in range(1, len(text)):
            stream = security.StreamRedactor()
            out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
            assert out == text.replace(token, "[REDACTED: credential]"), (cut, out)


@pytest.mark.parametrize(
    "text",
    [
        "my_{token}_name",
        "my_{token}_ end",
        "my__{token}__ end",
        "see _{token}_name",
        "see __{token}__name",
        "see _{token} end",
        "see {token}_ end",
        "see __{token}_ end",
        "see _{token}__ end",
        "see ___{token}__ end",
        "see ____{token}____ end",
    ],
)
def test_underscores_that_are_not_a_pair_of_marks_change_nothing(text: str) -> None:
    written = text.format(token=vendor_key())
    assert security.redact(written) == written
    for cut in range(1, len(written)):
        stream = security.StreamRedactor()
        out = stream.feed(written[:cut]) + stream.feed(written[cut:]) + stream.flush()
        assert out == written, (cut, out)


def test_the_warning_names_a_credential_without_carrying_it() -> None:
    token = vendor_key()
    cleaned, credential_warnings, _urls = security.redact_with_findings(f"key {token}")
    assert credential_warnings
    assert all(token not in warning for warning in credential_warnings)
    assert token not in cleaned


def test_the_project_already_tiers_this_shape_a_secret() -> None:
    """The spelling and the tier were in the repo before the row was."""
    assert SK_VENDOR_TOKEN.startswith(_VENDOR_PREFIX)
    assert RULE_TIERS["vendor-key"] == "secret"


# ── No false hits ──

_B64_PICTURE = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

_QUIET = {
    "commit sha": "d55e99d3c397376b80d71a01102cd4eb43a56335",
    "uuid": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
    "a base64 picture": "data:image/png;base64," + _B64_PICTURE,
    "the library": _VENDOR_PREFIX + "learn is installed",
    "a question": "a" + _VENDOR_PREFIX + "me-anything",
    "a numbered task": "ta" + _VENDOR_PREFIX + "1 is done",
    "a file path": "/home/someone/projects/" + _VENDOR_PREFIX + "tools/readme.md",
    "a spinner class": 'class="' + _VENDOR_PREFIX + "circle " + _VENDOR_PREFIX + 'child"',
    "a css property": "--" + _VENDOR_PREFIX + "proj-colour: red;",
}


@pytest.mark.parametrize("name", sorted(_QUIET))
def test_ordinary_text_that_only_looks_like_a_key_is_left_alone(name: str) -> None:
    text = _QUIET[name]
    assert security.redact(text) == text, name


def test_a_short_run_after_the_prefix_is_not_a_key() -> None:
    """Below the issued floor the shape carries too little to be one."""
    text = "x " + vendor_key(19) + " y"
    assert security.redact(text) == text


# ── The two shapes that read as a gap and are not one ──


@pytest.mark.parametrize("prefix", ["ghp_", "gho_", "ghu_", "ghs_", "ghr_"])
@pytest.mark.parametrize("where", sorted(placings("x")))
def test_a_forge_token_with_its_own_check_digits_is_already_hidden(prefix: str, where: str) -> None:
    """Whatever stands before it, and whether or not a key name does."""
    token = github_classic(prefix)
    text = placings(token)[where]
    assert token not in security.redact(text), (prefix, where)


def test_a_forge_token_built_without_its_check_digits_is_not_that_token() -> None:
    """Why a probe that makes one up reads a gap that is not there.

    The body decides the six digits that close the token. A run of the right length
    with the wrong digits is a string of that alphabet, not a forge token, and the
    row declines it on purpose.
    """
    valid = github_classic("ghp_")
    assert valid not in security.redact(valid)
    wrong = valid[:-6] + synth(6, ALNUM, seed=9)
    assert wrong != valid
    assert security.redact(wrong) == wrong


def test_a_cloud_key_id_stays_visible_and_its_paired_secret_does_not() -> None:
    """The ID is an identifier the table keeps; it is how the paired secret is found."""
    key_id = cloud_key_id()
    secret = aws_secret()
    cleaned = security.redact(f"{key_id} {secret}")
    assert key_id in cleaned
    assert secret not in cleaned
