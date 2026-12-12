"""The backend SDK's ``check_mcp_tool_arguments`` (seam level 92), by reference.

What is pinned: the name is published at its level; it forwards to the
``kiro_crew.validation`` facade's ``validate_mcp_tool_arguments`` at call time with the
caller's own two objects, and nothing is coerced first; it refuses what
``serve_mcp_tools`` repairs (a number sent for a string, missing arguments); on every
refusal class it answers as the gateway's own validator does; and its signature offers
none of the private validator's keywords.
"""

from __future__ import annotations

import copy
import inspect

import pytest

from kiro_crew import validation
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import mcp_arguments
from kiro_crew.validation import ValidationError
from kiro_crew.validation_parts import json_schema_args

_LEVEL = 92
_NAME = "check_mcp_tool_arguments"

#: The schemas a read-only app server lists for its tools, in the shape such a server
#: builds them: a list tool with a string filter and an integer limit, a get tool with a
#: required string key, and a tool that takes no argument.
_LIST_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "description": "Filter to one status."},
        "limit": {"type": "integer", "description": "Max rows."},
    },
    "required": [],
}
_GET_SCHEMA = {
    "type": "object",
    "properties": {"fp": {"type": "string", "description": "The fingerprint."}},
    "required": ["fp"],
}
_NO_ARGS_SCHEMA = {"type": "object", "properties": {}, "required": []}
_STRING_STATUS = {"type": "object", "properties": {"status": {"type": "string"}}}


def _refusal(check, arguments, schema) -> str | None:
    """The text of the ``ValidationError`` *check* raises, or ``None`` when it accepts."""
    try:
        check(arguments, schema)
    except ValidationError as exc:
        return str(exc)
    return None


def _nested(depth: int) -> dict:
    value: dict = {}
    for _ in range(depth):
        value = {"a": value}
    return value


# ── the name and its level ──────────────────────────────────────────────────


def test_the_check_is_exported_at_its_level() -> None:
    assert sdk._LAZY_EXPORTS[_NAME] == "mcp_arguments"
    assert sdk._EXPORT_LEVELS[_NAME] == _LEVEL
    assert _NAME in sdk.__all__
    assert sdk.SDK_LEVEL >= _LEVEL
    assert getattr(sdk, _NAME) is mcp_arguments.check_mcp_tool_arguments


def test_the_signature_carries_only_arguments_and_schema() -> None:
    # The private validator also takes ``_path`` and ``_depth``; neither is offered.
    assert list(inspect.signature(sdk.check_mcp_tool_arguments).parameters) == [
        "arguments",
        "input_schema",
    ]


def test_no_exception_class_is_exported_with_it() -> None:
    # An app catches the refusal as ``Exception``; the class stays the gateway's.
    assert "ValidationError" not in sdk._LAZY_EXPORTS
    assert ValidationError.__mro__[1] is Exception


# ── by reference, with nothing coerced first ────────────────────────────────


def test_the_check_forwards_to_the_gateway_validator_at_call_time(monkeypatch) -> None:
    calls: list = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))

    def never(*_args, **_kwargs):
        raise AssertionError("the check coerced the arguments first")

    monkeypatch.setattr(validation, "validate_mcp_tool_arguments", record)
    monkeypatch.setattr(validation, "coerce_mcp_tool_args_json_schema", never)
    arguments, schema = {"status": 5}, dict(_STRING_STATUS)

    assert sdk.check_mcp_tool_arguments(arguments, schema) is None

    assert calls == [((arguments, schema), {})]
    args, _kwargs = calls[0]
    assert args[0] is arguments and args[1] is schema


def test_the_check_refuses_what_serve_mcp_tools_coerces() -> None:
    assert _refusal(sdk.check_mcp_tool_arguments, {"status": 5}, _STRING_STATUS) is not None
    # The loop that owns the whole call repairs the number first, and then accepts it.
    repaired = validation.coerce_mcp_tool_args_json_schema({"status": 5}, _STRING_STATUS)
    assert repaired == {"status": "5"}
    assert _refusal(validation.validate_mcp_tool_arguments, repaired, _STRING_STATUS) is None


def test_the_check_refuses_missing_arguments() -> None:
    # ``serve_mcp_tools`` reads ``None`` as ``{}``; the check alone does not.
    assert _refusal(sdk.check_mcp_tool_arguments, None, _NO_ARGS_SCHEMA) is not None
    assert _refusal(sdk.check_mcp_tool_arguments, {}, _NO_ARGS_SCHEMA) is None


@pytest.mark.parametrize(
    "arguments, schema",
    [
        pytest.param({"status": 5}, _LIST_SCHEMA, id="number-for-a-string-filter"),
        pytest.param({"fp": 42}, _GET_SCHEMA, id="number-for-a-string-key"),
        pytest.param([1, 2, 3], _LIST_SCHEMA, id="array-for-the-object"),
        pytest.param([1, 2, 3], _NO_ARGS_SCHEMA, id="array-for-no-arguments"),
    ],
)
def test_the_check_refuses_a_wrong_shape_against_an_app_servers_schemas(arguments, schema):
    assert _refusal(sdk.check_mcp_tool_arguments, arguments, schema) is not None


@pytest.mark.parametrize(
    "arguments, schema",
    [
        pytest.param({"status": "open", "limit": 3}, _LIST_SCHEMA, id="list"),
        pytest.param({"fp": "a1b2"}, _GET_SCHEMA, id="get"),
        pytest.param({}, _NO_ARGS_SCHEMA, id="no-arguments"),
    ],
)
def test_the_check_accepts_a_call_that_fits_an_app_servers_schemas(arguments, schema):
    assert sdk.check_mcp_tool_arguments(arguments, schema) is None


# ── the answer is the gateway's ─────────────────────────────────────────────

_ONE_STRING = {"type": "object", "properties": {"a": {"type": "string"}}}


@pytest.mark.parametrize(
    "arguments, schema",
    [
        pytest.param({"a": 1}, None, id="no-schema"),
        pytest.param({"b": "x"}, _ONE_STRING, id="unknown-key"),
        pytest.param(
            {"a": "x"}, {"type": "object", "properties": {"a": {"type": "text"}}}, id="unknown-type"
        ),
        pytest.param(
            {}, {"type": "object", "oneOf": [{"type": "object"}]}, id="unenforced-keyword"
        ),
        pytest.param({"a": 1}, {"type": "object", "properties": {"a": False}}, id="false-schema"),
        pytest.param(
            _nested(json_schema_args._MCP_ARGS_MAX_DEPTH + 2),
            {"type": "object", "additionalProperties": True},
            id="past-the-depth-cap",
        ),
        pytest.param(
            {"a": "x" * (json_schema_args._MCP_ARGS_MAX_STRING + 1)},
            _ONE_STRING,
            id="past-the-string-cap",
        ),
        pytest.param({}, {**_ONE_STRING, "required": ["a"]}, id="missing-required"),
        pytest.param(
            {"a": "z"}, {"type": "object", "properties": {"a": {"enum": ["x", "y"]}}}, id="enum"
        ),
        pytest.param(
            {"a": "y"},
            {"type": "object", "properties": {"a": {"type": "string", "pattern": "^x+$"}}},
            id="pattern",
        ),
        pytest.param(
            {"n": 0},
            {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}},
            id="minimum",
        ),
        pytest.param(
            {"a": "xyz"},
            {"type": "object", "properties": {"a": {"type": "string", "maxLength": 2}}},
            id="maxLength",
        ),
        pytest.param(
            {"l": [1]},
            {"type": "object", "properties": {"l": {"type": "array", "minItems": 2}}},
            id="minItems",
        ),
        pytest.param(
            {"l": [1, 1]},
            {"type": "object", "properties": {"l": {"type": "array", "uniqueItems": True}}},
            id="uniqueItems",
        ),
    ],
)
def test_the_check_answers_as_the_gateway_on_each_refusal_class(arguments, schema) -> None:
    ours = _refusal(sdk.check_mcp_tool_arguments, copy.deepcopy(arguments), schema)
    gateway = _refusal(
        json_schema_args.validate_mcp_tool_arguments, copy.deepcopy(arguments), schema
    )
    assert ours is not None
    assert ours == gateway


def test_an_integral_float_is_rewritten_as_the_gateway_does() -> None:
    arguments = {"n": 3.0}
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    assert sdk.check_mcp_tool_arguments(arguments, schema) is None
    assert arguments == {"n": 3} and type(arguments["n"]) is int


# ── it adds no reach ────────────────────────────────────────────────────────


def test_the_module_only_refuses() -> None:
    assert mcp_arguments.__all__ == [_NAME]
    before = dict(vars(mcp_arguments))
    assert sdk.check_mcp_tool_arguments({"status": "open"}, _LIST_SCHEMA) is None
    assert _refusal(sdk.check_mcp_tool_arguments, {"status": 5}, _LIST_SCHEMA) is not None
    assert dict(vars(mcp_arguments)) == before
