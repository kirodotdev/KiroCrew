"""``$ref``, ``anyOf``, ``oneOf`` and ``x-`` keys in the MCP argument check."""

from __future__ import annotations

import pytest

from kiro_crew.validation_parts import json_schema_args as jsa
from kiro_crew.validation_parts.json_schema_args import (
    ValidationError,
    validate_mcp_tool_arguments,
)

#: The shape Python tool servers publish for a nested model and an optional argument.
_NESTED = {
    "type": "object",
    "required": ["message"],
    "properties": {
        "message": {"$ref": "#/$defs/Message"},
        "limit": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": None},
    },
    "$defs": {
        "Message": {
            "type": "object",
            "required": ["to"],
            "properties": {
                "to": {"type": "array", "items": {"$ref": "#/$defs/Address"}},
                "count": {"type": "integer"},
            },
        },
        "Address": {"type": "string", "minLength": 3},
    },
}


_INT = {"type": "integer"}


def _props(*names: str, **more) -> dict:
    return {"type": "object", "properties": {n: {} for n in names}, **more}


def _one(sub: dict, **root) -> dict:
    return {"type": "object", "properties": {"a": sub}, **root}


@pytest.mark.parametrize(
    "arguments",
    [
        {"message": {"to": ["a@b"]}},
        {"message": {"to": []}, "limit": None},
        {"message": {"to": ["a@b"], "count": 2}, "limit": 5},
    ],
)
def test_a_nested_model_is_checked_through_its_ref(arguments):
    validate_mcp_tool_arguments(arguments, _NESTED)


@pytest.mark.parametrize(
    "arguments, says",
    [
        ({"message": {"to": ["x"]}}, "shorter than minLength 3"),
        ({"message": {}}, "to"),
        ({"message": {"to": [], "bcc": "x"}}, "unknown field"),
        ({"message": {"to": []}, "limit": "5"}, "matches none of the `anyOf`"),
        ({"message": {"to": []}, "limit": True}, "matches none of the `anyOf`"),
    ],
)
def test_what_the_ref_or_the_alternatives_forbid_is_refused(arguments, says):
    with pytest.raises(ValidationError, match=says) as caught:
        validate_mcp_tool_arguments(arguments, _NESTED)
    assert not isinstance(caught.value, jsa.SchemaUnusable)


@pytest.mark.parametrize(
    "ref",
    ["https://example.com/s.json", "s/$defs/x", "#", "#/$defs/none", "#/type", 7, None],
)
def test_a_ref_that_leaves_the_schema_or_names_no_schema_makes_it_unusable(ref):
    with pytest.raises(jsa.SchemaUnusable):
        validate_mcp_tool_arguments({"a": 1}, _one({"$ref": ref}, **{"$defs": {"x": {}}}))


def test_a_pointer_is_unescaped():
    schema = _one({"$ref": "#/$defs/x~1y~0z"}, **{"$defs": {"x/y~z": {"type": "string"}}})
    validate_mcp_tool_arguments({"a": "s"}, schema)
    with pytest.raises(ValidationError, match="expected string"):
        validate_mcp_tool_arguments({"a": 1}, schema)


def test_a_keyword_beside_a_ref_still_applies():
    schema = _one({"$ref": "#/$defs/s", "maxLength": 2}, **{"$defs": {"s": {"type": "string"}}})
    with pytest.raises(ValidationError, match="2"):
        validate_mcp_tool_arguments({"a": "long"}, schema)


def test_a_ref_loop_is_refused():
    loop = {"p": {"$ref": "#/$defs/q"}, "q": {"$ref": "#/$defs/p"}}
    with pytest.raises(jsa.SchemaUnusable, match="loop"):
        validate_mcp_tool_arguments({"a": 1}, _one({"$ref": "#/$defs/p"}, **{"$defs": loop}))


def test_a_model_that_names_itself_is_checked_as_deep_as_the_value_goes():
    node = {"type": "object", "properties": {"next": {"$ref": "#/$defs/n"}, "v": {"type": "null"}}}
    schema = _one({"$ref": "#/$defs/n"}, **{"$defs": {"n": node}})
    validate_mcp_tool_arguments({"a": {"next": {"next": {"v": None}}}}, schema)
    with pytest.raises(ValidationError, match="expected null"):
        validate_mcp_tool_arguments({"a": {"next": {"next": {"v": 1}}}}, schema)


def test_alternatives_that_multiply_end_at_the_step_cap(monkeypatch):
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 50)
    wide = {f"l{i}": {"anyOf": [{"$ref": f"#/$defs/l{i + 1}"}] * 4} for i in range(3)}
    schema = _one({"$ref": "#/$defs/l0"}, **{"$defs": {**wide, "l3": _INT}})
    with pytest.raises(jsa.SchemaUnusable, match="too many steps"):
        validate_mcp_tool_arguments({"a": 1}, schema)


def test_a_long_plain_list_costs_no_steps(monkeypatch):
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 5)
    validate_mcp_tool_arguments({"a": [1] * 60}, _one({"type": "array", "items": _INT}))


def test_a_free_form_object_that_may_be_null_costs_no_steps_for_its_size(monkeypatch):
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 5)
    free = {"type": "object", "additionalProperties": True}
    schema = _one({"anyOf": [free, {"type": "null"}]})
    validate_mcp_tool_arguments({"a": {"rows": [[0] * 9] * 9}}, schema)
    rows = _one({"anyOf": [{"type": "array"}, {"type": "null"}]})
    validate_mcp_tool_arguments({"a": [0] * 9}, rows)
    deep: dict = {}
    for _ in range(jsa._MCP_ARGS_MAX_DEPTH + 1):
        deep = {"n": deep}
    with pytest.raises(ValidationError, match="nesting depth"):
        validate_mcp_tool_arguments({"a": deep}, schema)
    with pytest.raises(ValidationError, match="max length"):
        validate_mcp_tool_arguments({"a": {"s": ["x" * (jsa._MCP_ARGS_MAX_STRING + 1)]}}, schema)


def test_alternatives_match_one_pattern_against_one_string_once(monkeypatch):
    asked = []
    monkeypatch.setattr(jsa, "_bounded_pattern_search", lambda p, v: asked.append((p, v)) or True)
    word = {"type": "string", "pattern": "^a$"}
    schema = {"type": "object", "properties": {"a": {"anyOf": [word] * 9}, "b": word}}
    validate_mcp_tool_arguments({"a": "a", "b": "a"}, schema)
    assert asked == [("^a$", "a")]


def test_a_ref_beside_a_nested_id_makes_the_schema_unusable():
    inner = {"$id": "http://e/inner", "$defs": {"s": _INT}, "$ref": "#/$defs/s"}
    schema = _one(inner, **{"$id": "http://e/root", "$defs": {"s": {"type": "string"}}})
    with pytest.raises(jsa.SchemaUnusable, match="nested `.id`"):
        validate_mcp_tool_arguments({"a": "hi"}, schema)
    named = _props("$id", **{"$id": "http://e/root", "$defs": {"r": _props("r")}})
    validate_mcp_tool_arguments({"r": 1}, {**named, "$ref": "#/$defs/r"})


def test_one_of_takes_exactly_one_branch():
    schema = _one({"oneOf": [{"type": "integer"}, {"type": "number"}]})
    validate_mcp_tool_arguments({"a": 1.5}, schema)
    with pytest.raises(ValidationError, match="matches 2 of the `oneOf`"):
        validate_mcp_tool_arguments({"a": 1}, schema)


@pytest.mark.parametrize(
    "sub, value, kept",
    [
        pytest.param({"$ref": "#/$defs/i"}, 3.0, int, id="ref"),
        pytest.param({"anyOf": [_INT, {"type": "null"}]}, 3.0, int, id="anyOf"),
        pytest.param({"oneOf": [{"type": "string"}, _INT]}, 3.0, int, id="oneOf"),
        pytest.param({"anyOf": [{"$ref": "#/$defs/i"}, {"type": "null"}]}, 3.0, int, id="both"),
        pytest.param({"anyOf": [_INT, {**_INT, "minimum": 0}]}, 3.0, int, id="two-ints"),
        pytest.param(
            {"$ref": "#/$defs/i", "anyOf": [{"type": "number"}]}, 3.0, int, id="ref-beside-number"
        ),
        pytest.param({"anyOf": [_INT, {"type": "number"}]}, 3.0, float, id="number-too"),
        pytest.param({"anyOf": [{"type": "number"}, {"type": "null"}]}, 3.0, float, id="number"),
    ],
)
def test_a_whole_float_becomes_an_int_as_it_does_without_a_ref(sub, value, kept):
    defs = {"$defs": {"i": _INT}}
    arguments = {"a": value}
    validate_mcp_tool_arguments(arguments, _one(sub, **defs))
    assert type(arguments["a"]) is kept
    arguments = {"a": [value]}
    validate_mcp_tool_arguments(arguments, _one({"type": "array", "items": sub}, **defs))
    assert type(arguments["a"][0]) is kept


def test_a_branch_that_loses_changes_nothing_in_the_arguments():
    ints = {"type": "array", "items": _INT}
    either = {"type": "array", "items": {"type": ["number", "string"]}}
    arguments = {"a": [3.0, "x"]}
    validate_mcp_tool_arguments(arguments, _one({"anyOf": [ints, either]}))
    assert type(arguments["a"][0]) is float
    arguments = {"a": [3.0]}
    validate_mcp_tool_arguments(arguments, _one({"anyOf": [ints, {"type": "null"}]}))
    assert type(arguments["a"][0]) is int


#: Keys split between an object's own ``properties`` and what it is composed of.
_SPLIT = {
    **_props("a", required=["a"]),
    "$ref": "#/$defs/r",
    "anyOf": [_props("b", required=["b"]), _props("c", required=["c"])],
    "$defs": {"r": _props("r")},
}


@pytest.mark.parametrize("keys", ["ab", "ac", "abr", "abc"])
def test_a_key_that_an_accepting_schema_lists_is_known(keys):
    validate_mcp_tool_arguments({k: 1 for k in keys}, _SPLIT)


@pytest.mark.parametrize(
    "keys, says",
    [
        pytest.param("abz", "z: unknown field", id="listed-nowhere"),
        pytest.param("a", "matches none", id="no-branch"),
        pytest.param("br", "a: required", id="own-rule"),
    ],
)
def test_a_split_object_stays_closed(keys, says):
    with pytest.raises(ValidationError, match=says):
        validate_mcp_tool_arguments({k: 1 for k in keys}, _SPLIT)


def test_a_key_listed_only_by_a_branch_that_lost_is_unknown():
    schema = {**_props("a"), "anyOf": [_props("b", required=["n"]), _props("c")]}
    validate_mcp_tool_arguments({"a": 1, "c": 1}, schema)
    with pytest.raises(ValidationError, match="b: unknown field"):
        validate_mcp_tool_arguments({"a": 1, "b": 1}, schema)


def test_a_key_counts_when_another_accepting_branch_lists_none():
    schema = {**_props("a"), "anyOf": [{"required": ["a"]}, _props("b")]}
    validate_mcp_tool_arguments({"a": 1, "b": 1}, schema)


def test_a_branch_with_only_required_does_not_open_a_closed_object():
    schema = {**_props("a", "b"), "anyOf": [{"required": ["a"]}, {"required": ["b"]}]}
    validate_mcp_tool_arguments({"a": 1}, schema)
    with pytest.raises(ValidationError, match="z: unknown field"):
        validate_mcp_tool_arguments({"a": 1, "z": 1}, schema)


def test_a_branch_with_only_required_leaves_the_keys_of_a_ref_closed():
    schema = {"$ref": "#/$defs/r", "anyOf": [{"required": ["r"]}], "$defs": {"r": _props("r")}}
    validate_mcp_tool_arguments({"r": 1}, schema)
    with pytest.raises(ValidationError, match="z: unknown field"):
        validate_mcp_tool_arguments({"r": 1, "z": 1}, schema)


def test_no_extra_keys_in_a_ref_refuses_the_keys_beside_it():
    closed = {"$defs": {"r": _props("r", additionalProperties=False)}}
    with pytest.raises(ValidationError, match="a: unknown field"):
        validate_mcp_tool_arguments({"a": 1}, {**_props("a"), "$ref": "#/$defs/r", **closed})


def test_a_branch_that_takes_any_object_keeps_its_say():
    either = _one({"anyOf": [_props("x"), {"type": "object"}]})
    validate_mcp_tool_arguments({"a": {"other": 1}}, either)
    extra = _one({"anyOf": [_props("x"), _props("y", additionalProperties=_INT)]})
    validate_mcp_tool_arguments({"a": {"other": 1}}, extra)
    with pytest.raises(ValidationError, match="unknown field"):
        validate_mcp_tool_arguments({"a": {"other": "s"}}, extra)


@pytest.mark.parametrize("branches", [[], {}, "x", None, [1]])
def test_malformed_alternatives_make_the_schema_unusable(branches):
    with pytest.raises(jsa.SchemaUnusable):
        validate_mcp_tool_arguments({"a": 1}, _one({"anyOf": branches}))


def test_a_branch_the_check_cannot_read_is_not_skipped():
    schema = _one({"anyOf": [{"type": "integer"}, {"not": {"type": "string"}}]})
    with pytest.raises(jsa.SchemaUnusable, match="not"):
        validate_mcp_tool_arguments({"a": 1}, schema)


def test_an_extension_key_is_a_note_and_other_unknown_keys_are_not():
    validate_mcp_tool_arguments({"a": "o"}, _one({"type": "string", "x-mcp-header": "owner"}))
    with pytest.raises(jsa.SchemaUnusable):
        validate_mcp_tool_arguments({"a": "o"}, _one({"type": "string", "multipleOf": 2}))


_LONG = "admin" + "x" * jsa._PATTERN_VALUE_MAX_LEN
_ADMIN = {"type": "string", "pattern": "^admin"}
_DEEP = {"$ref": "#/$defs/deep"}
_DEEP_DEFS = {"$defs": {"deep": {"type": "object", "additionalProperties": _DEEP}}}


def _nest(levels: int) -> dict:
    value: dict = {}
    for _ in range(levels):
        value = {"n": value}
    return value


@pytest.mark.parametrize(
    "unsure, value",
    [
        pytest.param(_ADMIN, _LONG, id="value-too-long-for-a-pattern"),
        pytest.param({"type": "string", "pattern": "("}, "a", id="invalid-pattern"),
        pytest.param({"anyOf": [_ADMIN, {"type": "null"}]}, _LONG, id="inside-anyOf"),
        pytest.param({"oneOf": [_ADMIN, {"type": "null"}]}, _LONG, id="inside-oneOf"),
        pytest.param(_one(_props("p")), {"a": {"q": 1}}, id="key-nobody-lists"),
    ],
)
def test_one_of_does_not_count_a_branch_it_cannot_decide_as_a_miss(unsure, value):
    with pytest.raises(ValidationError) as caught:
        validate_mcp_tool_arguments({"a": value}, _one({"oneOf": [unsure, {}]}))
    assert not isinstance(caught.value, jsa.SchemaUnusable)


@pytest.mark.parametrize(
    "branch, value, says",
    [
        pytest.param(_DEEP, _nest(jsa._MCP_ARGS_MAX_DEPTH + 1), "nesting depth", id="deep"),
        pytest.param({}, "x" * (jsa._MCP_ARGS_MAX_STRING + 1), "max length", id="long"),
    ],
)
def test_a_branch_that_takes_anything_does_not_lift_the_size_caps(branch, value, says):
    schema = _one({"oneOf": [branch, {"type": ["object", "string"]}]}, **_DEEP_DEFS)
    with pytest.raises(ValidationError, match=says):
        validate_mcp_tool_arguments({"a": value}, schema)


@pytest.mark.parametrize(
    "branch, value",
    [
        pytest.param({"type": "object"}, {f"k{i}": 0 for i in range(3200)}, id="members"),
        pytest.param({"uniqueItems": True}, ["x" * 3200], id="compared"),
        pytest.param({"type": "string", "pattern": "^x"}, "x", id="pattern-child"),
    ],
)
def test_a_step_that_grows_with_the_value_costs_more_steps(monkeypatch, branch, value):
    monkeypatch.setattr(jsa, "_bounded_pattern_search", lambda p, v: True)
    schema = _one({"anyOf": [branch, {"type": "null"}]})
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 90)
    with pytest.raises(jsa.SchemaUnusable, match="too many steps"):
        validate_mcp_tool_arguments({"a": value}, schema)
    validate_mcp_tool_arguments({"a": value}, _one(branch))
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 210)
    validate_mcp_tool_arguments({"a": value}, schema)


def test_any_of_takes_a_value_another_branch_accepts_beside_an_undecided_one():
    validate_mcp_tool_arguments({"a": _LONG}, _one({"anyOf": [_ADMIN, {"type": "string"}]}))
    with pytest.raises(ValidationError, match="could not be safely evaluated"):
        validate_mcp_tool_arguments({"a": _LONG}, _one({"anyOf": [_ADMIN, {"type": "null"}]}))


def test_a_branch_that_also_breaks_a_rule_is_a_miss_whatever_came_first():
    def kind(name: str, key: str) -> dict:
        return {"type": "object", "properties": {"o": _props(key), "kind": {"const": name}}}

    schema = _one({"oneOf": [kind("p", "p"), kind("q", "q")]})
    validate_mcp_tool_arguments({"a": {"o": {"q": 1}, "kind": "q"}}, schema)
    with pytest.raises(ValidationError, match="p: unknown field"):
        validate_mcp_tool_arguments({"a": {"o": {"p": 1}, "kind": "q"}}, schema)


def test_a_pointer_is_percent_decoded_and_may_step_into_a_list():
    defs = {"$defs": {"space key": {"type": "string"}, "either": {"anyOf": [{}, _INT]}}}
    validate_mcp_tool_arguments({"a": "s"}, _one({"$ref": "#/$defs/space%20key"}, **defs))
    second = _one({"$ref": "#/$defs/either/anyOf/1"}, **defs)
    validate_mcp_tool_arguments({"a": 1}, second)
    with pytest.raises(ValidationError, match="expected integer"):
        validate_mcp_tool_arguments({"a": "s"}, second)
    for index in ("2", "-1", "01", "x", "\u0661"):
        with pytest.raises(jsa.SchemaUnusable, match="names nothing"):
            ref = {"$ref": f"#/$defs/either/anyOf/{index}"}
            validate_mcp_tool_arguments({"a": 1}, _one(ref, **defs))


@pytest.mark.parametrize("note", ["examples", "default", "enum", "const", "x-sample"])
def test_an_id_in_sample_data_does_not_move_a_ref(note):
    data = {"$id": "invoice-1"}
    sample = {note: [data] if note in ("examples", "enum") else data}
    schema = _one({"$ref": "#/$defs/i"}, **{"$defs": {"i": _INT, "s": sample}})
    validate_mcp_tool_arguments({"a": 1}, schema)


@pytest.mark.parametrize("name", ["examples", "default", "x-sample"])
def test_an_id_under_a_property_named_like_sample_data_still_counts(name):
    inner = {"type": "object", "properties": {name: {"$id": "http://e/i"}}}
    schema = _one({"$ref": "#/$defs/i"}, **{"$defs": {"i": _INT, "s": inner}})
    with pytest.raises(jsa.SchemaUnusable, match="nested `.id`"):
        validate_mcp_tool_arguments({"a": 1}, schema)


def test_a_whole_float_inside_a_value_two_branches_take_is_an_int_when_both_say_so():
    ints = {"type": "array", "items": _INT}
    arguments = {"a": [3.0]}
    validate_mcp_tool_arguments(arguments, _one({"anyOf": [ints, {**ints, "minItems": 1}]}))
    assert type(arguments["a"][0]) is int
    numbers = {"type": "array", "items": {"type": "number"}}
    arguments = {"a": [3.0]}
    validate_mcp_tool_arguments(arguments, _one({"anyOf": [ints, numbers]}))
    assert type(arguments["a"][0]) is float
