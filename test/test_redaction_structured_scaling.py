"""The credential plan stays linear in the number of ``token=`` and ``Bearer`` values.

A tool result can hold thousands of ``token=`` or ``Authorization: Bearer`` values, each
over a detector hit, and the plan checks each ``token`` value against the other Secret
hits (``compat._exempting_tokens``). Comparing every value with every hit costs about 9 s
for a 954 KB result, on the gateway loop. These tests count the work instead of timing it,
so a slow runner cannot make them flaky.
"""

from __future__ import annotations

from dataclasses import replace
from typing import SupportsIndex

import pytest
from redaction_structured_cases import assert_linear_work, jwe, jwt

from kiro_crew.security import redaction
from kiro_crew.security.redaction_structured import tokens
from kiro_crew.security.redaction_structured.table import TABLE
from kiro_crew.testing.synthetic_credentials import github_classic

_TOK = github_classic(seed=5)
_TAG = redaction.REDACTED_CREDENTIAL_TAG

#: (head, tail) around a token on one line; the whole value after the head is masked.
_LINES = {
    "token_param": ("https://h.example/p?token=", ".tail"),
    "bearer": ("Authorization: Bearer ", "~tail"),
}


@pytest.mark.parametrize("name", _LINES)
def test_each_value_over_a_detector_hit_is_masked(name: str) -> None:
    head, tail = _LINES[name]
    text = f"{head}{_TOK}{tail}\n" * 3
    assert redaction.redact_credentials(text)[0] == f"{head}{_TAG}\n" * 3


@pytest.mark.parametrize("name", _LINES)
def test_many_values_over_detector_hits_cost_linear_work(name: str) -> None:
    head, tail = _LINES[name]
    unit = f"{head}{_TOK}{tail}\n"
    assert_linear_work(lambda n: (unit * (n // len(unit) + 1))[:n], redaction.redact_credentials)


# ── A run of ``eyJ`` starts with dots between them ──
#
# Every start of such a run reads to the end of the run. Slicing and splitting the rest
# of the run for each start costs about 0.35 s for one 16 KB run. A start with more dots
# than any JWT or JWE row has segments is skipped before the slice.


class _Counted(str):
    """A text that counts the characters sliced out of it: the copying work of a reader."""

    copied = 0

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        out = super().__getitem__(key)
        self.copied += len(out)
        return out


def _copied(text: str) -> int:
    counted = _Counted(text)
    tokens.detect_jose(counted, TABLE.jose, True, 0, TABLE.formats)
    return counted.copied


def _dotted(size: int) -> str:
    return ("eyJ." * (size // 4 + 1))[:size]


def test_a_dotted_run_of_jose_starts_copies_linear_text() -> None:
    # Both sizes are under the longest JOSE row, where each start still reads the run.
    small, large = _copied(_dotted(4000)), _copied(_dotted(8000))
    assert large <= small * 5 // 2 + 1000, (small, large)


@pytest.mark.parametrize("dots", range(5))
@pytest.mark.parametrize(
    "token", [jwt(), jwe(), jwe(direct=True, tag_len=0)], ids=["jwt", "jwe", "jwe_empty_tag"]
)
def test_a_token_after_dotted_jose_starts_is_still_read(token: str, dots: int) -> None:
    head = "eyJ." * 40
    text = f"{head}{token}{'.' * dots} tail"
    # More than three trailing dots, an empty last segment's included, are not sentence
    # dots: no row reads the token.
    unread = dots + token.endswith(".") > 3
    kept = text if unread else f"{head}{_TAG}{'.' * dots} tail"
    assert redaction.redact_credentials(text)[0] == kept


def test_the_skip_follows_the_row_with_most_segments() -> None:
    # A row of seven segments: a token with six dots reads, whatever the shipped rows hold.
    five = next(row for row in TABLE.jose if row.id == "jwe")
    seven = replace(five, segments=7, segment_lengths=five.segment_lengths + ((0, 9), (0, 9)))
    token = jwe() + ".ab.cd"
    hits, _ = tokens.detect_jose("eyJ." * 9 + token, (seven,), True, 0, ())
    assert [(h.start, h.end) for h in hits] == [(36, 36 + len(token))]


def test_a_text_without_a_jose_start_lists_no_dots(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_args: object) -> list[int]:
        raise AssertionError("the dots of a run were listed")

    monkeypatch.setattr(tokens, "_inner_dots", never)
    text = "The build finished and the report is ready. " * 40
    assert redaction.redact_credentials(text)[0] == text
