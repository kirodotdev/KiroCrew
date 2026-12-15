"""``body_int`` behaves as ``int()`` except that an infinite number raises ``ValueError``.

A handler keeps its own ``except (TypeError, ValueError)``; ``OverflowError`` from
``1e999`` must not escape it.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.body_numbers import body_int


class TestBodyInt:
    @pytest.mark.parametrize(
        "value, expected", [(5, 5), ("7", 7), (3.9, 3), (True, 1), (" 12 ", 12)]
    )
    def test_a_finite_number_converts_as_int_does(self, value, expected):
        assert body_int(value) == expected

    @pytest.mark.parametrize("text", ["1e999", "-1e999"])
    def test_a_parsed_infinite_number_raises_value_error(self, text):
        with pytest.raises(ValueError, match="not a finite number"):
            body_int(json.loads(text))

    def test_the_overflow_error_is_the_cause(self):
        with pytest.raises(ValueError) as caught:
            body_int(float("inf"))
        assert isinstance(caught.value.__cause__, OverflowError)

    @pytest.mark.parametrize("value", ["abc", "", "1.5", float("nan")])
    def test_a_non_numeric_value_raises_value_error(self, value):
        with pytest.raises(ValueError):
            body_int(value)

    @pytest.mark.parametrize("value", [None, [], {}])
    def test_a_wrong_type_raises_type_error(self, value):
        with pytest.raises(TypeError):
            body_int(value)
