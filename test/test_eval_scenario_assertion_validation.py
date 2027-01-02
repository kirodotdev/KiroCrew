"""A scenario file with an assertion that cannot be checked is refused at load, not mid-run."""

from __future__ import annotations

import json

import pytest

from kiro_crew.eval.scenario import parse_scenario_text


def _scenario(assertion: dict) -> str:
    return json.dumps(
        {
            "name": "s",
            "sessions": [{"name": "a", "turns": [{"user": "hi", "assertions": [assertion]}]}],
        }
    )


@pytest.mark.parametrize(
    "assertion",
    [
        {"type": "contains", "value": 42},
        {"type": "contains", "value": None},
        {"type": "regex", "value": "("},
        {"type": "regex", "value": ["a"]},
        {"type": "contains", "value": "x", "case_sensitive": "false"},
    ],
)
def test_an_unusable_assertion_is_refused_at_load(assertion):
    with pytest.raises(ValueError):
        parse_scenario_text(_scenario(assertion), ".json")


def test_a_valid_assertion_still_loads():
    s = parse_scenario_text(
        _scenario({"type": "regex", "value": "a+", "case_sensitive": True}), ".json"
    )
    assert s.sessions[0].turns[0].assertions[0].case_sensitive is True
