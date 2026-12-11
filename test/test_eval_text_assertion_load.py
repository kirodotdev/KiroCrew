"""A text assertion a turn could never check is refused when its scenario loads.

``contains``, ``not_contains`` and ``equals`` compare the reply with a text, and
``regex`` searches it with a pattern. A number or ``yes`` written unquoted in a YAML
file, or a pattern that does not compile, would raise on the first reply, after the
model has answered, and take the turn's other assertions with it. The loader names
the assertion instead, as it does for a tool assertion.
"""

from __future__ import annotations

import argparse
import json

import pytest

from kiro_crew.cli_commands_eval import _load_user_scenarios
from kiro_crew.eval.scenario import AssertionType, parse_scenario_text

TEXT_TYPES = ("contains", "not_contains", "equals", "regex")


def _scenario(assertion: dict) -> str:
    turn = {"user": "hello", "assertions": [assertion]}
    return json.dumps({"name": "demo", "sessions": [{"name": "one", "turns": [turn]}]})


@pytest.mark.parametrize("kind", TEXT_TYPES)
@pytest.mark.parametrize("value", [2024, True, None, 1.5, ["a"], {"a": 1}])
def test_a_text_assertion_without_text_is_refused_at_load(kind: str, value: object) -> None:
    with pytest.raises(ValueError, match=rf"{kind} needs 'value' as text"):
        parse_scenario_text(_scenario({"type": kind, "value": value}), ".json")


@pytest.mark.parametrize("pattern", ["(", "[a-", "*x", "a{2,1}"])
def test_a_regex_that_does_not_compile_is_refused_at_load(pattern: str) -> None:
    with pytest.raises(ValueError, match="regex 'value' is not a valid pattern"):
        parse_scenario_text(_scenario({"type": "regex", "value": pattern}), ".json")


def test_a_loaded_text_assertion_checks_without_raising() -> None:
    kinds = (*TEXT_TYPES, "judge")
    for kind in kinds:
        text = "a+" if kind == "regex" else "2024"
        scenario = parse_scenario_text(_scenario({"type": kind, "value": text}), ".json")
        assertion = scenario.sessions[0].turns[0].assertions[0]
        assert assertion.type == AssertionType(kind)
        assert isinstance(assertion.check("the 2024 reply a"), bool)


def test_a_missing_or_empty_value_still_loads() -> None:
    for assertion in ({"type": "contains"}, {"type": "equals", "value": ""}):
        parse_scenario_text(_scenario(assertion), ".json")


def test_yaml_number_value_is_refused_and_quoted_one_loads() -> None:
    pytest.importorskip("yaml")
    body = "name: demo\nsessions:\n- name: one\n  turns:\n  - user: hi\n    assertions:\n"
    with pytest.raises(ValueError, match="contains needs 'value' as text"):
        parse_scenario_text(body + "    - {type: contains, value: 2024}\n", ".yaml")
    loaded = parse_scenario_text(body + "    - {type: contains, value: '2024'}\n", ".yaml")
    assert loaded.sessions[0].turns[0].assertions[0].value == "2024"


def test_the_run_command_names_the_file_and_the_assertion(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bad.json").write_text(_scenario({"type": "regex", "value": "("}), encoding="utf-8")
    args = argparse.Namespace(
        eval_dir=None, eval_file=str(tmp_path / "bad.json"), scenarios=[], all_scenarios=False
    )
    assert _load_user_scenarios(args) is None
    err = capsys.readouterr().err
    assert "cannot load scenario bad.json" in err
    assert "regex 'value' is not a valid pattern" in err
