"""``$ref``, ``anyOf``, ``oneOf`` and ``x-`` keys in the MCP argument check."""

from __future__ import annotations

import json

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
    with pytest.raises(ValidationError, match="too many steps"):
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
    monkeypatch.setattr(
        jsa, "_bounded_pattern_search", lambda p, v, **_: asked.append((p, v)) or True
    )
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


_BOTH = pytest.mark.parametrize("keyword", ["anyOf", "oneOf"])


@_BOTH
@pytest.mark.parametrize(
    "branch, value, says",
    [
        pytest.param({"type": "string"}, 1, "", id="type"),
        pytest.param({"type": ["string", "null"]}, 1, "", id="type-list"),
        pytest.param(False, 1, "", id="false-schema"),
        pytest.param({"enum": [2]}, 1, "", id="enum"),
        pytest.param({"const": 2}, 1, "", id="const"),
        pytest.param({"minLength": 2}, "x", "", id="minLength"),
        pytest.param({"maxLength": 0}, "x", "", id="maxLength"),
        pytest.param({"minimum": 2}, 1, "", id="minimum"),
        pytest.param({"maximum": 0}, 1, "", id="maximum"),
        pytest.param({"exclusiveMinimum": 1}, 1, "", id="exclusiveMinimum"),
        pytest.param({"exclusiveMaximum": 1}, 1, "", id="exclusiveMaximum"),
        pytest.param({"minItems": 1}, [], "", id="minItems"),
        pytest.param({"maxItems": 0}, [1], "", id="maxItems"),
        pytest.param({"uniqueItems": True}, [1, 1], "", id="uniqueItems"),
        pytest.param({"required": ["k"]}, {}, "", id="required"),
        pytest.param({"additionalProperties": False}, {"k": 1}, "", id="closed-by-the-author"),
        pytest.param({"anyOf": [{"type": "null"}]}, 1, "", id="nested-none"),
        pytest.param(_ADMIN, _LONG, "safely evaluated", id="value-too-long-for-a-pattern"),
        pytest.param({"pattern": "("}, "a", "safely evaluated", id="invalid-pattern"),
        pytest.param({"pattern": "a{99999999999}"}, "a", "safely", id="repeat-too-large"),
        pytest.param({"anyOf": [_ADMIN, {"type": "null"}]}, _LONG, "safely", id="in-anyOf"),
        pytest.param({"oneOf": [_ADMIN, {"type": "null"}]}, _LONG, "safely", id="in-oneOf"),
        pytest.param(_one(_props("p")), {"a": {"q": 1}}, "unknown field", id="key-nobody-lists"),
        pytest.param({"type": "int"}, "a", "unknown type", id="unknown-type"),
        pytest.param({"type": ["int", "null"]}, "a", "unknown type", id="unknown-type-in-list"),
        pytest.param({"type": []}, "a", "unknown type", id="no-type-in-list"),
        pytest.param({"type": 7}, "a", "malformed", id="malformed"),
        pytest.param({"not": {}}, "a", "unsupported", id="unsupported"),
        pytest.param({"$ref": "#/$defs/none"}, "a", "names nothing", id="dangling-ref"),
        pytest.param({"$ref": "#/$defs/loop"}, "a", "loop", id="loop"),
        pytest.param({"$ref": "https://e.x/s"}, "a", "outside itself", id="remote-ref"),
        pytest.param({"$id": "s", "$ref": "#/$defs/loop"}, "a", "nested", id="nested-id"),
        pytest.param({}, {1: "a"}, "keys must be strings", id="key-not-a-string"),
        pytest.param({"anyOf": []}, "a", "malformed", id="empty-alternatives"),
    ],
)
def test_only_a_value_the_schema_forbids_is_a_miss(keyword, branch, value, says):
    loop = {"$defs": {"loop": {"$ref": "#/$defs/loop"}}}
    # ``anyOf`` needs one match, so a branch only this check cannot decide changes nothing.
    undecided = says.startswith("safely") or says == "unknown field"
    schema = _one({keyword: [branch, {}]}, **loop)
    if not says or (undecided and keyword == "anyOf"):
        validate_mcp_tool_arguments({"a": value}, schema)
        schema = _one({"anyOf": [branch, {"const": 0}]}, **loop)
        says = says or "matches none"
    with pytest.raises(ValidationError, match=says):
        validate_mcp_tool_arguments({"a": value}, schema)


_DRAFT_7 = {"$schema": "http://json-schema.org/draft-07/schema#"}
_S = {"definitions": {"s": {"type": "string"}}}


@pytest.mark.parametrize(
    "beside", [{"minLength": 3}, {"properties": {}}, {"anyOf": [{}]}, {"oneOf": [{}]}]
)
@pytest.mark.parametrize(
    "draft",
    ["http://json-schema.org/draft-07/schema#", "https://json-schema.org/draft-07/schema"],
)
def test_an_old_draft_with_a_rule_beside_a_ref_makes_the_schema_unusable(draft, beside):
    sub = {"$ref": "#/definitions/s", **beside}
    for schema in (_one(sub, **_S), _one({"oneOf": [{"type": "string"}, sub]}, **_S)):
        with pytest.raises(jsa.SchemaUnusable, match="its draft ignores"):
            validate_mcp_tool_arguments({"a": "ab"}, {"$schema": draft, **schema})


def test_an_old_draft_with_only_notes_beside_a_ref_is_checked():
    sub = {"$ref": "#/definitions/s", "description": "d", "default": "x", "x-note": 1}
    schema = {**_DRAFT_7, "$ref": "#/definitions/t", **_S}
    schema["definitions"] = {**_S["definitions"], "t": _one(sub)}
    validate_mcp_tool_arguments({"a": "ab"}, schema)
    with pytest.raises(ValidationError, match="expected string"):
        validate_mcp_tool_arguments({"a": 1}, schema)


def test_a_newer_draft_applies_the_rule_beside_a_ref():
    newer = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
    schema = _one({"$ref": "#/definitions/s", "minLength": 3}, **_S, **newer)
    validate_mcp_tool_arguments({"a": "abc"}, schema)
    with pytest.raises(ValidationError, match="minLength"):
        validate_mcp_tool_arguments({"a": "ab"}, schema)


_REF_OR_NONE = {"anyOf": [{"$ref": "#/definitions/s"}, {"type": "null"}]}
_DRAFT_4 = "http://json-schema.org/draft-04/schema#"
_UNREAD = "does not read"


@pytest.mark.parametrize(
    "draft",
    [
        _DRAFT_4,
        "https://json-schema.org/draft-06/schema",
        "http://json-schema.org/schema#",
        "https://json-schema.org/draft/2030-01/schema",
        "https://vendor.example/draft-07/schema",
        "",
        7,
    ],
)
@pytest.mark.parametrize(
    "sub, value",
    [
        # Draft 4 has no ``const``, so both schemas take the value there.
        ({"oneOf": [{"type": "string"}, {"const": "fixed"}]}, "other"),
        ({"anyOf": [{"type": "string"}]}, "s"),
        ({"$ref": "#/definitions/s"}, "s"),
        ({"type": "string", "x-note": 1}, "s"),
        ({"type": "string", "$defs": {}}, "s"),
    ],
)
def test_a_draft_this_check_does_not_read_makes_the_new_keywords_unusable(draft, sub, value):
    plain = _one({"type": "string"}, **{"$schema": draft})
    validate_mcp_tool_arguments({"a": value}, plain)
    root = {"definitions": {"s": {"type": "string"}}} if "$ref" in sub else {}
    with pytest.raises(jsa.SchemaUnusable, match=_UNREAD):
        validate_mcp_tool_arguments({"a": value}, _one(sub, **root, **{"$schema": draft}))


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(
            _one({"$ref": "#/$defs/s"}, **{"$defs": {"s": {"$schema": _DRAFT_4}}}), id="ref-target"
        ),
        pytest.param(
            _one({"oneOf": [{}, {"$id": "http://e/i", "$schema": _DRAFT_4, "const": 1}]}),
            id="nested-id",
        ),
        pytest.param(
            _one({"$schema": _DRAFT_4, "items": {"anyOf": [{}]}}), id="above-the-alternatives"
        ),
    ],
)
def test_a_draft_named_anywhere_in_the_schema_counts(schema):
    with pytest.raises(jsa.SchemaUnusable, match=_UNREAD):
        validate_mcp_tool_arguments({"a": ["s"]}, schema)


def test_a_property_called_schema_names_no_draft():
    schema = {**_props("$schema"), "anyOf": [{}]}
    validate_mcp_tool_arguments({"$schema": _DRAFT_4}, schema)


@pytest.mark.parametrize("draft", ["draft-07", "draft/2019-09", "draft/2020-12"])
@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("end", ["", "#"])
def test_the_drafts_this_check_reads(draft, scheme, end):
    schema = _one(_REF_OR_NONE, **_S)
    schema["$schema"] = f"{scheme}://json-schema.org/{draft}/schema{end}"
    validate_mcp_tool_arguments({"a": "s"}, schema)
    with pytest.raises(ValidationError, match="matches none"):
        validate_mcp_tool_arguments({"a": 1}, schema)


@pytest.mark.parametrize(
    "holder",
    [
        {"default": {"$schema": _DRAFT_4}},
        {"examples": [{"$schema": _DRAFT_4, "$id": "http://e/i"}]},
        {"x-note": {"$schema": _DRAFT_4}},
        {"enum": [{"$schema": _DRAFT_4}, None]},
    ],
)
def test_a_draft_named_in_data_does_not_count(holder):
    nothing = {"$ref": "#/$defs/none"}
    schema = _one({"anyOf": [{"type": "object"}, nothing], **holder}, **{"$defs": {"none": {}}})
    validate_mcp_tool_arguments({"a": None}, schema)


@pytest.mark.parametrize(
    "ref, root",
    [
        ("#/x-parts/s", {"x-parts": {"s": {}}}),
        ("#/default/s", {"default": {"s": {}}}),
        ("#/$defs/s/examples/0", {"$defs": {"s": {"examples": [{}]}}}),
    ],
)
def test_a_ref_into_data_makes_the_schema_unusable(ref, root):
    with pytest.raises(jsa.SchemaUnusable, match="names data"):
        validate_mcp_tool_arguments({"a": "s"}, _one({"$ref": ref}, **root))


@pytest.mark.parametrize("name", ["default", "x-part", "enum", "properties"])
def test_a_ref_reaches_a_definition_whatever_its_name(name):
    schema = _one({"$ref": f"#/$defs/{name}/properties/{name}"})
    schema["$defs"] = {name: {"properties": {name: {"type": "string"}}}}
    validate_mcp_tool_arguments({"a": "s"}, schema)
    with pytest.raises(ValidationError, match="expected string"):
        validate_mcp_tool_arguments({"a": 1}, schema)


#: ECMAScript takes "b" here, an unset group being empty there; Python does not.
_APART = {"pattern": r"^(a)?b\1$"}
_UNDECIDED = "does not match pattern"


@pytest.mark.parametrize(
    "branch",
    [
        pytest.param(_APART, id="pattern"),
        pytest.param({"anyOf": [_APART, {"type": "null"}]}, id="in-an-anyOf"),
        pytest.param({"$ref": "#/$defs/apart"}, id="behind-a-ref"),
        pytest.param({"oneOf": [_APART, {"type": "null"}]}, id="in-a-second-oneOf"),
    ],
)
def test_one_of_never_drops_an_alternative_for_its_pattern(branch):
    schema = _one({"oneOf": [{"const": "b"}, branch]}, **{"$defs": {"apart": _APART}})
    with pytest.raises(ValidationError, match=_UNDECIDED):
        validate_mcp_tool_arguments({"a": "b"}, schema)


def test_one_of_does_not_drop_an_inner_one_of_that_counted_two():
    """Python's ``\\d`` takes this digit and ECMAScript's does not, so the inner count is one there."""
    inner = {"oneOf": [{"type": "string"}, {"pattern": r"^\d$"}]}
    with pytest.raises(ValidationError, match="matches 2") as caught:
        validate_mcp_tool_arguments({"a": "\u0663"}, _one({"oneOf": [{"type": "string"}, inner]}))
    assert not isinstance(caught.value, jsa._Mismatch)


def test_one_of_drops_an_alternative_for_any_other_rule_beside_a_pattern():
    slug = {"type": "string", "pattern": "^[a-z]+$"}
    kinds = [{"properties": {"kind": {"const": k}, "slug": slug}} for k in ("x", "y")]
    schema = _one({"oneOf": kinds})
    validate_mcp_tool_arguments({"a": {"kind": "y", "slug": "ab"}}, schema)
    with pytest.raises(ValidationError, match=_UNDECIDED):
        validate_mcp_tool_arguments({"a": {"kind": "y", "slug": "A"}}, schema)


#: Text a double rounds: it is read as 9007199254740992.0.
_ROUNDED = "9007199254740993.0"


@pytest.mark.parametrize(
    "branch, value",
    [
        pytest.param('{"const": %s}' % _ROUNDED, "9007199254740993", id="const"),
        pytest.param('{"enum": [{"n": [%s]}]}' % _ROUNDED, '{"n": [9007199254740993]}', id="enum"),
        pytest.param('{"maximum": %s}' % _ROUNDED, "9007199254740993", id="maximum"),
        pytest.param('{"minimum": -%s}' % _ROUNDED, "-9007199254740993", id="minimum"),
        pytest.param('{"exclusiveMaximum": %s}' % _ROUNDED, "9007199254740992", id="below"),
        pytest.param('{"exclusiveMinimum": -%s}' % _ROUNDED, "-9007199254740992", id="above"),
        pytest.param('{"exclusiveMaximum": 0.50000000000000000001}', "0.5", id="fraction"),
        pytest.param('{"minimum": 1e400}', "1" + "0" * 401, id="past-every-double"),
        pytest.param('{"type": "integer"}', "1e400", id="infinite-integer"),
        pytest.param('{"uniqueItems": true}', "[1e400, 1e401]", id="infinite-items"),
    ],
)
def test_one_of_never_drops_an_alternative_for_a_rounded_number(branch, value):
    """Each number is read as a double, so the text may have meant one the rule takes."""
    schema = _one({"oneOf": [{}, json.loads(branch)]})
    with pytest.raises(ValidationError) as caught:
        validate_mcp_tool_arguments({"a": json.loads(value)}, schema)
    assert not isinstance(caught.value, jsa._Mismatch)


@pytest.mark.parametrize(
    "lost, value",
    [
        ({"const": 9007199254740992}, 9007199254740993),
        ({"const": 1}, True),
        ({"const": 1.5}, 2.5),
        ({"enum": [[1.0], "1"]}, 1),
        ({"exclusiveMaximum": 3}, 3),
        ({"maximum": 1.5}, 2),
        ({"minimum": 1e400}, 5),
    ],
)
def test_one_of_drops_an_alternative_for_a_number_that_does_differ(lost, value):
    validate_mcp_tool_arguments({"a": value}, _one({"oneOf": [{}, lost]}))


@pytest.mark.parametrize("enum", ["ab", {"a": 1}, 7, None])
@pytest.mark.parametrize("wrap", [lambda sub: sub, lambda sub: {"oneOf": [sub, {}]}])
def test_an_enum_that_is_no_list_makes_the_schema_unusable(wrap, enum):
    with pytest.raises(jsa.SchemaUnusable, match="malformed `enum`"):
        validate_mcp_tool_arguments({"a": "a"}, _one(wrap({"enum": enum})))


def test_any_of_drops_an_alternative_for_its_pattern_or_its_count():
    schema = _one({"anyOf": [{"pattern": "^caf\u00e9$"}, {"type": "null"}]})
    validate_mcp_tool_arguments({"a": "caf\u00e9"}, schema)
    with pytest.raises(ValidationError, match="matches none"):
        validate_mcp_tool_arguments({"a": "th\u00e9"}, schema)
    twice = {"oneOf": [{}, {}]}
    validate_mcp_tool_arguments({"a": 1}, _one({"anyOf": [twice, {"const": 1}]}))
    with pytest.raises(ValidationError, match="matches none"):
        validate_mcp_tool_arguments({"a": 1}, _one({"anyOf": [twice, {"const": 0}]}))


@pytest.mark.parametrize("source", ["raise MemoryError", "import json,re,sys\nsys.exit(1)", "("])
def test_a_pattern_child_that_fails_gives_no_verdict(monkeypatch, source):
    monkeypatch.setattr(jsa, "_PATTERN_CHILD_SRC", source)
    assert jsa._bounded_pattern_search("a", "b") is None


@_BOTH
def test_a_branch_that_uses_up_the_budget_refuses_the_call(monkeypatch, keyword):
    schema = _one({keyword: [{"items": _INT}, {"type": "null"}]})
    validate_mcp_tool_arguments({"a": [1] * 50}, schema)
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 20)
    with pytest.raises(ValidationError, match="too many steps"):
        validate_mcp_tool_arguments({"a": [1] * 50}, schema)


@pytest.mark.parametrize("undecided_first", [True, False])
@pytest.mark.parametrize(
    "keyword, other, says",
    [
        pytest.param("anyOf", {"type": "string"}, "", id="anyOf-another-accepts"),
        pytest.param("anyOf", {"type": "null"}, "safely evaluated", id="anyOf-none-accepts"),
        pytest.param("oneOf", {"type": "string"}, "safely evaluated", id="oneOf-another-accepts"),
        pytest.param("oneOf", {"type": "null"}, "safely evaluated", id="oneOf-none-accepts"),
    ],
)
def test_a_pattern_not_run_on_a_long_text(keyword, other, says, undecided_first):
    branches = [_ADMIN, other] if undecided_first else [other, _ADMIN]
    schema = _one({keyword: branches})
    if not says:
        validate_mcp_tool_arguments({"a": "x" * 5000}, schema)
        return
    with pytest.raises(ValidationError, match=says):
        validate_mcp_tool_arguments({"a": "x" * 5000}, schema)


@pytest.mark.parametrize(
    "value, says",
    [
        pytest.param(_nest(jsa._MCP_ARGS_MAX_DEPTH), "nesting depth", id="deep"),
        pytest.param({"s": ["x" * (jsa._MCP_ARGS_MAX_STRING + 1)]}, "max length", id="long"),
    ],
)
@pytest.mark.parametrize(
    "sub",
    [
        pytest.param(True, id="true"),
        pytest.param({"type": "object"}, id="plain"),
        pytest.param({"additionalProperties": True}, id="extra"),
        pytest.param({"anyOf": [{"additionalProperties": {}}, True]}, id="anyOf"),
        pytest.param({"oneOf": [{"additionalProperties": _DEEP}, True]}, id="oneOf"),
        pytest.param({"$ref": "#/$defs/deep"}, id="ref"),
    ],
)
def test_the_size_caps_hold_whatever_the_schema_says(sub, value, says):
    root = {"properties": {"o": sub}, **_DEEP_DEFS}
    with pytest.raises(ValidationError, match=says):
        validate_mcp_tool_arguments({"o": value}, root)


def test_a_type_list_with_an_unknown_name_still_takes_what_a_known_one_names():
    schema = _one({"type": ["int", "string"]})
    validate_mcp_tool_arguments({"a": "s"}, schema)
    with pytest.raises(jsa.SchemaUnusable, match="unknown type"):
        validate_mcp_tool_arguments({"a": 1}, schema)


_WORDS = {"type": "array", "items": {"type": "string", "pattern": "^x"}}


@pytest.mark.parametrize(
    "sub, metered",
    [
        pytest.param({"$ref": "#/$defs/o"}, True, id="ref"),
        pytest.param({"anyOf": [{"$ref": "#/$defs/o"}, {"type": "null"}]}, True, id="branch"),
        pytest.param({"properties": {"words": _WORDS}}, False, id="plain"),
    ],
)
def test_the_budget_holds_below_a_ref_through_properties_and_items(monkeypatch, sub, metered):
    asked = []
    monkeypatch.setattr(jsa, "_bounded_pattern_search", lambda p, v, **_: asked.append(v) or True)
    most = jsa._MCP_ARGS_MAX_STEPS // jsa._MCP_ARGS_PATTERN_STEPS
    schema = _one(sub, **{"$defs": {"o": {"properties": {"words": _WORDS}}}})
    value = {"a": {"words": [f"x{i}" for i in range(most + 1)]}}
    if not metered:
        validate_mcp_tool_arguments(value, schema)
        assert len(asked) == most + 1
        return
    with pytest.raises(ValidationError, match="too many steps"):
        validate_mcp_tool_arguments(value, schema)
    assert len(asked) <= most


@pytest.mark.parametrize("sub", [{"$ref": "#/$defs/i"}, {"anyOf": [_INT, {"type": "null"}]}])
def test_the_budget_ends_with_the_ref_or_alternatives_it_was_opened_for(monkeypatch, sub):
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 20)
    schema = {
        "properties": {"r": sub, "plain": {"type": "array", "items": _INT}},
        "$defs": {"i": _INT},
    }
    validate_mcp_tool_arguments({"r": 1, "plain": [1] * 60}, schema)


def test_a_true_schema_below_a_ref_is_charged(monkeypatch):
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 20)
    schema = _one({"$ref": "#/$defs/l"}, **{"$defs": {"l": {"type": "array", "items": True}}})
    with pytest.raises(ValidationError, match="too many steps"):
        validate_mcp_tool_arguments({"a": [1] * 30}, schema)


@pytest.mark.parametrize(
    "branch, value",
    [
        pytest.param({"type": "object"}, {f"k{i}": 0 for i in range(3200)}, id="members"),
        pytest.param({"uniqueItems": True}, ["x" * 3200], id="compared"),
        pytest.param({"type": "string", "pattern": "^x"}, "x", id="pattern-child"),
        pytest.param({"enum": [*range(3200), "x"]}, "x", id="long-enum"),
        pytest.param({"properties": {f"k{i}": {} for i in range(3200)}}, {}, id="long-schema"),
        pytest.param({"const": [[0] * 3200]}, [[0] * 3200], id="const"),
    ],
)
def test_a_step_that_grows_with_the_value_costs_more_steps(monkeypatch, branch, value):
    monkeypatch.setattr(jsa, "_bounded_pattern_search", lambda p, v, **_: True)
    schema = _one({"anyOf": [branch, {"type": "null"}]})
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 90)
    with pytest.raises(ValidationError, match="too many steps"):
        validate_mcp_tool_arguments({"a": value}, schema)
    validate_mcp_tool_arguments({"a": value}, _one(branch))
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 210)
    validate_mcp_tool_arguments({"a": value}, schema)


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


def test_a_ref_named_many_times_is_looked_up_once(monkeypatch):
    seen = []
    unquote = jsa.urllib.parse.unquote
    monkeypatch.setattr(jsa.urllib.parse, "unquote", lambda ref: seen.append(ref) or unquote(ref))
    schema = _one({"type": "array", "items": {"$ref": "#/$defs/i"}}, **{"$defs": {"i": _INT}})
    validate_mcp_tool_arguments({"a": [1] * 9}, schema)
    assert seen == ["$defs/i"]


@pytest.mark.parametrize("keyword", ["const", "enum"])
def test_comparing_a_long_text_costs_more_steps(monkeypatch, keyword):
    text = "x" * jsa._MCP_ARGS_MAX_STRING
    same = {"const": text} if keyword == "const" else {"enum": [text]}
    schema = _one({"anyOf": [same, {"type": "null"}]})
    validate_mcp_tool_arguments({"a": text}, schema)
    monkeypatch.setattr(jsa, "_MCP_ARGS_MAX_STEPS", 25)
    with pytest.raises(ValidationError, match="too many steps"):
        validate_mcp_tool_arguments({"a": text}, schema)


def test_a_pattern_that_runs_out_of_time_uses_up_the_budget_fast(monkeypatch):
    asked = []

    def run(argv, **_kwargs):
        asked.append(argv)
        raise jsa.subprocess.TimeoutExpired(argv, 2)

    monkeypatch.setattr(jsa.subprocess, "run", run)
    words = {"type": "array", "items": {"pattern": "^(a+)+$"}}
    schema = _one({"anyOf": [words, {"type": "array"}]})
    validate_mcp_tool_arguments({"a": ["a!0"]}, schema)
    asked.clear()
    with pytest.raises(ValidationError, match="too many steps"):
        validate_mcp_tool_arguments({"a": [f"a!{i}" for i in range(20)]}, schema)
    assert len(asked) == 4


@pytest.mark.parametrize(
    "pattern, value",
    [
        pytest.param("(", "s", id="invalid"),
        pytest.param("^" + "a" * jsa._PATTERN_MAX_LEN, "s", id="long-pattern"),
        pytest.param("^a", "a" * jsa._PATTERN_VALUE_MAX_LEN, id="long-text"),
    ],
)
def test_a_pattern_that_never_ran_is_no_timeout(pattern, value):
    words = {"type": "array", "items": {"pattern": pattern}}
    schema = _one({"anyOf": [words, {"type": "array"}]})
    validate_mcp_tool_arguments({"a": [f"{value}{i}" for i in range(6)]}, schema)
