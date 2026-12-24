"""A model reply that ends inside its JSON value is unparsable, not its first nested element."""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew.knowledge.extractor import EntityExtractor
from kiro_crew.llm_helpers import _extract_json_of_type, parse_llm_json, parse_llm_json_list
from kiro_crew.task_planner import parse_tasks

# Every kind of token a cut can land in, after one complete nested object and list.
_REPLY = (
    '{"entities": [{"name": "Payments API", "aliases": []}, {"name": "Ledger"}],\n'
    ' "flags": [true, false, null, -1.5e-3, 2E+4, 0.5, NaN, Infinity, -Infinity],\n'
    r' "summary": "say \"hi\" \\ \u00e9 \ud83d\ude00 {x} [y]"}'
)
_FIRST_CUT = _REPLY.index(', {"name": "Ledger"')


def test_a_reply_cut_at_any_offset_has_no_value() -> None:
    # Compared as text, because NaN is not equal to itself.
    assert json.dumps(parse_llm_json(_REPLY)) == json.dumps(json.loads(_REPLY))
    for cut in range(_FIRST_CUT, len(_REPLY)):
        for prefix in ("", "Here you go:\n```json\n", "Use {placeholder}: "):
            for suffix in ("", "\n "):
                text = prefix + _REPLY[:cut] + suffix
                assert parse_llm_json(text) is None, text
                assert parse_llm_json_list(text) is None, text


def test_an_earlier_value_does_not_stand_in_for_the_one_that_was_cut() -> None:
    text = 'Example: {"steps": [1]}\nPlan: {"steps": [{"title": "a"}, {"ti'
    assert _extract_json_of_type(text, dict, prefer=lambda value: "steps" in value) is None


@pytest.mark.parametrize(
    "preamble",
    ["use {placeholder}: ", "{true story} ", "[note] ", r"{\u12 path} ", "{-} ", "[1.] "],
)
def test_a_stray_delimiter_before_the_value_is_still_skipped(preamble: str) -> None:
    assert parse_llm_json(preamble + '{"a": 1}') == {"a": 1}


def test_a_cut_extraction_reply_is_no_payload() -> None:
    assert EntityExtractor(None)._parse_payload(_REPLY[: _REPLY.index("edger")]) is None


def test_a_cut_plan_logs_the_parse_error(caplog: pytest.LogCaptureFixture) -> None:
    plan = json.dumps({"steps": [{"title": "one"}, {"title": "two"}, {"title": "three"}]})
    with caplog.at_level(logging.ERROR, logger="kiro_crew.task_planner"):
        assert parse_tasks(plan[: plan.index("hree")]) == []
    assert "Failed to parse tasks JSON" in caplog.text
