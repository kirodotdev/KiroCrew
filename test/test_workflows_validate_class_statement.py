"""``validate`` reports a module-level ``class`` statement.

The sandbox namespace has ``SAFE_BUILTINS`` and ``ctx`` only, so building a class at
run time needs a builtin it does not have. A module-level ``class`` statement always
runs, so such a script reaches ``exec`` and raises ``NameError`` there. ``validate``
reports it with the compile-stage errors: a run refuses it, a save path keeps saving
it and returns the text as a warning. See docs/system-specs/modules/workflows.md,
"Module-level ``class`` statements".
"""

from __future__ import annotations

import pytest

from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.validate import validate

NOW = "2026-12-11T00:00:00Z"
HEAD = 'META = {"name": "x"}\n'
TAIL = 'async def workflow(ctx):\n    return "x"\n'

ONE_CLASS = HEAD + "class Finding:\n    kind = 'note'\n\n" + TAIL
EXCEPTION_CLASS = HEAD + "class RetryableError(Exception):\n    pass\n\n" + TAIL
TWO_CLASSES = HEAD + "class A:\n    pass\n\nclass B:\n    pass\n\n" + TAIL
CLASS_AND_COMPILE_ERROR = HEAD + "class A:\n    pass\n\n" + TAIL + "\nreturn 1\n"


def _message(name: str, line: int) -> str:
    return (
        f"class statement '{name}' at line {line} — not available in the workflow sandbox "
        f"(it cannot build a class; use a dict or a function)"
    )


async def _echo(prompt, opts):
    return f"echo:{prompt}"


async def _run(source: str):
    return await WorkflowRunner(agent_fn=_echo).run(source, run_id="wf_class", now=NOW)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (ONE_CLASS, [_message("Finding", 2)]),
        (EXCEPTION_CLASS, [_message("RetryableError", 2)]),
        (TWO_CLASSES, [_message("A", 2), _message("B", 5)]),
    ],
    ids=["one class", "exception class", "two classes in source order"],
)
def test_a_module_level_class_statement_is_reported(source: str, expected: list[str]) -> None:
    result = validate(source)
    assert result.ok is False
    assert result.errors == expected
    assert result.compile_errors == expected
    assert result.save_errors == []


def test_a_compile_stage_error_comes_first_and_both_are_compile_errors() -> None:
    result = validate(CLASS_AND_COMPILE_ERROR)
    assert result.ok is False
    assert len(result.errors) == 2, result.errors
    assert result.errors[0].startswith("syntax error: 'return' outside function")
    assert result.errors[1] == _message("A", 2)
    assert result.compile_errors == result.errors
    assert result.save_errors == []


@pytest.mark.asyncio
async def test_a_run_refuses_the_script_at_validate_with_the_class_text() -> None:
    result = await _run(TWO_CLASSES)
    assert result.ok is False
    assert result.error == "; ".join([_message("A", 2), _message("B", 5)])
    assert [event.type for event in result.events] == ["run_started", "run_failed"]
    assert result.events[-1].data["where"] == "validate"


@pytest.mark.asyncio
async def test_start_refuses_the_script_with_the_class_text() -> None:
    from kiro_crew.workflows.service import WorkflowService

    out = await WorkflowService(sessions=None, persist=False).start(ONE_CLASS)
    assert out == {"error": _message("Finding", 2), "errors": [_message("Finding", 2)]}


def _service(tmp_path):
    from kiro_crew.workflows.library import WorkflowDefinitionLibrary
    from kiro_crew.workflows.service import WorkflowService

    return WorkflowService(
        sessions=None, persist=False, definition_library=WorkflowDefinitionLibrary(tmp_path)
    )


def test_save_and_update_keep_saving_and_return_the_class_text_as_a_warning(tmp_path) -> None:
    svc = _service(tmp_path)
    saved = svc.save_definition(ONE_CLASS, name="x")
    assert saved["ok"] is True, saved
    assert saved["warnings"] == [_message("Finding", 2)]
    definition = saved["definition"]
    updated = svc.update_definition(
        definition["id"], source=ONE_CLASS + "\n", expected_revision=definition["revision"]
    )
    assert updated["ok"] is True, updated
    assert updated["warnings"] == [_message("Finding", 2)]
    clean = svc.save_definition(HEAD + TAIL, name="y")
    assert clean["ok"] is True and "warnings" not in clean


@pytest.mark.asyncio
async def test_the_save_card_accepts_a_script_with_a_class_statement() -> None:
    from kiro_crew.change_card_catalog_kinds import KIND_WORKFLOW_SAVE
    from kiro_crew.dashboard.change_cards_readers import _workflow_context

    assert await _workflow_context(KIND_WORKFLOW_SAVE, {"source": ONE_CLASS}, {}, None) == {}


# Controls: each of these gives the same answer on a tree without the check.

HELPER_NEVER_CALLED = (
    HEAD + "def helper():\n    class Inner:\n        pass\n    return Inner\n\n" + TAIL
)
HELPER_CALLED = (
    HEAD
    + "def helper():\n    class Inner:\n        pass\n    return 'y'\n\n"
    + "async def workflow(ctx):\n    return helper()\n"
)
CLASS_UNDER_IF_FALSE = HEAD + "if False:\n    class Never:\n        pass\n\n" + TAIL
WORD_IN_A_STRING = (
    HEAD + "NOTE = 'class Finding: is only text here'\n\n"
    "async def workflow(ctx):\n    return NOTE[:5]\n"
)
NO_CLASS = HEAD + TAIL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "result"),
    [
        (HELPER_NEVER_CALLED, "x"),
        (CLASS_UNDER_IF_FALSE, "x"),
        (WORD_IN_A_STRING, "class"),
        (NO_CLASS, "x"),
    ],
    ids=["class in a helper never called", "class under if False", "word in a string", "no class"],
)
async def test_control_a_script_without_a_reached_module_level_class_validates_and_runs(
    source: str, result: str
) -> None:
    assert validate(source).ok is True
    ran = await _run(source)
    assert ran.ok is True, ran.error
    assert ran.result == result
    assert [event.type for event in ran.events] == ["run_started", "run_finished"]


@pytest.mark.asyncio
async def test_control_a_class_in_a_helper_that_is_called_validates_and_fails_at_run_time():
    assert validate(HELPER_CALLED).ok is True
    ran = await _run(HELPER_CALLED)
    assert ran.ok is False
    assert ran.error == "NameError('__build_class__ not found')"
    assert ran.events[-1].data["where"] == "exec"
