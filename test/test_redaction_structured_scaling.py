"""The credential plan stays linear in the number of ``token=`` and ``Bearer`` values.

A tool result can hold thousands of ``token=`` or ``Authorization: Bearer`` values, each
over a detector hit, and the plan checks each ``token`` value against the other Secret
hits (``compat._exempting_tokens``). Comparing every value with every hit costs about 9 s
for a 954 KB result, on the gateway loop. These tests count the work instead of timing it,
so a slow runner cannot make them flaky.
"""

from __future__ import annotations

import pytest
from redaction_structured_cases import assert_linear_work

from kiro_crew.security import redaction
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
