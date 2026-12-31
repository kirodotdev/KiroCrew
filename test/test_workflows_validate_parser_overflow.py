"""A script that overflows the parser's own stack is a validation error, not a crash.

A right-recursive chain (unary minus, ``not``, ``lambda:``, a conditional chain,
``**``, ``elif`` arms) fits under the size ceiling and makes the parser raise
``MemoryError``. ``validate`` answers it with the same reason as a deep
left-recursive chain.
"""

from __future__ import annotations

import ast

import pytest

from kiro_crew.workflows import validate as validate_module
from kiro_crew.workflows.validate import MAX_SCRIPT_BYTES, ValidationResult, validate

TOO_DEEP = "expression nesting is too deep to validate"
HEAD = "META = {'name': 'probe', 'description': 'd'}\nasync def workflow(ctx):\n"


def _body(expr: str) -> str:
    return HEAD + "    return " + expr + "\n"


RIGHT_RECURSIVE = {
    "unary_minus": lambda: _body("-" * 100000 + "1"),
    "not": lambda: _body("not " * 50000 + "1"),
    "lambda": lambda: _body("lambda: " * 20000 + "1"),
    "conditional": lambda: _body("1" + " if 1 else 1" * 15000),
    "power": lambda: _body("2" + "**2" * 60000),
    "elif": lambda: HEAD + "    if ctx: pass\n" + "    elif ctx: pass\n" * 10000,
}

LEFT_RECURSIVE = {
    "attribute": lambda: _body("ctx" + ".a" * 60000),
    "plus": lambda: _body("1" + "+1" * 60000),
    "subscript": lambda: _body("ctx" + "[0]" * 60000),
    "call": lambda: _body("ctx" + "()" * 60000),
}


_REAL_PARSE = ast.parse
FORCED_SOURCE = _body("1")


def _parse_raising(exc: BaseException):
    """An ``ast.parse`` stand-in that raises *exc* for the forced source only."""

    def parse(source: object, *args: object, **kwargs: object) -> ast.Module:
        if source == FORCED_SOURCE:
            raise exc
        return _REAL_PARSE(source, *args, **kwargs)  # type: ignore[arg-type]

    return parse


def _answer(source: str) -> ValidationResult:
    try:
        return validate(source)
    except MemoryError as exc:
        pytest.fail(f"validate raised MemoryError instead of answering: {exc}")


def _parser_overflows(source: str) -> bool:
    try:
        ast.parse(source)
    except MemoryError:
        return True
    except (SyntaxError, RecursionError):
        return False
    return False


@pytest.mark.parametrize("shape", sorted(RIGHT_RECURSIVE))
def test_validate_answers_a_right_recursive_chain_without_raising(shape: str) -> None:
    source = RIGHT_RECURSIVE[shape]()
    assert len(source.encode("utf-8")) <= MAX_SCRIPT_BYTES
    result = _answer(source)
    assert result.ok is False
    assert result.errors
    if _parser_overflows(source):
        assert result.errors == [TOO_DEEP]


def test_validate_answers_a_parser_stack_overflow_with_the_too_deep_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overflow = MemoryError("Parser stack overflowed - Python source too complex to parse")
    monkeypatch.setattr(validate_module.ast, "parse", _parse_raising(overflow))
    result = _answer(FORCED_SOURCE)
    assert result.ok is False
    assert result.errors == [TOO_DEEP]
    assert result.meta is None
    assert result.compile_errors == []


def test_validate_still_answers_a_recursion_error_from_the_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    too_deep = RecursionError("maximum recursion depth exceeded during compilation")
    monkeypatch.setattr(validate_module.ast, "parse", _parse_raising(too_deep))
    result = validate(FORCED_SOURCE)
    assert result.ok is False
    assert result.errors == [TOO_DEEP]


@pytest.mark.parametrize("shape", sorted(LEFT_RECURSIVE))
def test_validate_keeps_answering_a_left_recursive_chain(shape: str) -> None:
    result = validate(LEFT_RECURSIVE[shape]())
    assert result.ok is False
    assert result.errors == [TOO_DEEP]


def test_validate_keeps_reporting_a_syntax_error() -> None:
    result = validate(HEAD + "    return (\n")
    assert result.ok is False
    assert len(result.errors) == 1
    assert result.errors[0].startswith("syntax error:")


def test_validate_keeps_refusing_an_oversized_script() -> None:
    source = _body("1")
    result = validate(source, max_bytes=len(source.encode("utf-8")) - 1)
    assert result.ok is False
    assert result.errors == [f"script exceeds max size of {len(source.encode('utf-8')) - 1} bytes"]


def test_validate_keeps_accepting_a_small_valid_script() -> None:
    result = validate(_body("1"))
    assert result.ok is True
    assert result.errors == []
    assert result.meta == {"name": "probe", "description": "d"}
