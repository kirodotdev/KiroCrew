"""A task-plan source nested too deep is answered as an invalid plan.

``save_definition``, ``update_definition`` and ``promote_run_definition`` check a
task-plan source with ``decompose_yaml`` and answer ``{"ok": False, ...}`` for a
source that is not a valid plan. A flow sequence nested 3,000 levels deep (6 KB)
is refused by the nesting cap of the loader ``decompose_yaml`` parses with, as it
starts, so the parse never reaches the recursion limit: there a finalizer the
garbage collector happens to run fails for lack of stack, and pytest reports it
as an unraisable exception against the test. Each test calls the method as the
dashboard route does and turns a stray exception into a failed assertion.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

import pytest
from test_workflows_service import FakeSessions

import kiro_crew.workflows.library as workflow_library
from kiro_crew.task_planner import decompose_yaml
from kiro_crew.workflows.library import WorkflowDefinitionLibrary
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

GOOD_PLAN = "agents:\n  build:\n    prompt: build it\n"
UNPARSEABLE_PLAN = "agents: [unclosed\n"


def _nested(levels: int) -> str:
    return "agents: " + "[" * levels + "]" * levels


@pytest.fixture(autouse=True)
def _no_builtin_workflows(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr(
        workflow_library, "BUILTIN_WORKFLOWS_DIR", tmp_path / "no-builtin-workflows"
    )


@pytest.fixture
def library(tmp_path) -> WorkflowDefinitionLibrary:
    return WorkflowDefinitionLibrary(tmp_path / "library")


@pytest.fixture
def svc(library) -> WorkflowService:
    return WorkflowService(sessions=FakeSessions([]), persist=False, definition_library=library)


async def _reply(call: Callable[[], Awaitable[Any]]) -> dict[str, Any]:
    try:
        return await call()
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"the call raised {type(exc).__name__}: {exc}")


async def _save(svc: WorkflowService, source: str) -> dict[str, Any]:
    return await _reply(
        lambda: asyncio.to_thread(
            svc.save_definition, source, name="plan", source_format="task-plan"
        )
    )


async def _update(svc: WorkflowService, workflow_id: str, source: str) -> dict[str, Any]:
    return await _reply(
        lambda: asyncio.to_thread(
            svc.update_definition, workflow_id, source=source, expected_revision=1
        )
    )


def _refusal_text(source: str) -> str:
    """What ``decompose_yaml`` itself says about a source it refuses."""
    with pytest.raises((ValueError, KeyError)) as refused:
        decompose_yaml(source)
    return str(refused.value)


async def test_decompose_refuses_a_plan_nested_3000_deep_at_the_nesting_cap() -> None:
    with pytest.raises(ValueError, match="nested too deeply") as refused:
        decompose_yaml(_nested(3000))

    assert not isinstance(refused.value.__cause__, RecursionError)


async def test_decompose_refuses_a_plan_with_a_control_character_as_unparseable() -> None:
    # The reader checks the stream as the loader is built, so building it
    # must sit inside the YAMLError handler too.
    with pytest.raises(ValueError, match="^YAML is not parseable"):
        decompose_yaml(GOOD_PLAN + "\x00")


async def test_save_answers_a_plan_nested_3000_deep_as_invalid(svc, library) -> None:
    out = await _save(svc, _nested(3000))

    assert out["ok"] is False
    assert out["errors"]
    assert out["error"] == "; ".join(out["errors"])
    assert library.list() == []


async def test_update_answers_a_plan_nested_3000_deep_as_invalid(svc, library) -> None:
    saved = await _save(svc, GOOD_PLAN)
    workflow_id = saved["definition"]["id"]

    out = await _update(svc, workflow_id, _nested(3000))

    assert out["ok"] is False
    assert out["errors"]
    current = library.get(workflow_id)
    assert current["revision"] == 1
    assert current["source"] == GOOD_PLAN


async def test_promote_answers_a_run_plan_nested_3000_deep_as_invalid(svc, library) -> None:
    run_id = await svc.begin_host_run(
        name="Deep plan",
        source=_nested(3000),
        source_format="task-plan",
        task_id="task_123",
        driver="taskrunner",
    )
    await svc.pause(run_id)

    out = await _reply(lambda: svc.promote_run_definition(run_id, name="Deep plan"))

    assert out["ok"] is False
    assert out["errors"]
    assert library.list() == []


async def test_control_a_plan_nested_50_deep_keeps_the_refusal_text(svc, library) -> None:
    # 50 levels stay far below the depth the parser can take on any call stack.
    source = _nested(50)

    out = await _save(svc, source)

    assert out["ok"] is False
    assert out["errors"] == [_refusal_text(source)]
    assert library.list() == []


async def test_control_an_unparseable_plan_keeps_the_refusal_text(svc, library) -> None:
    out = await _save(svc, UNPARSEABLE_PLAN)

    assert out["ok"] is False
    assert out["errors"] == [_refusal_text(UNPARSEABLE_PLAN)]
    assert out["error"].startswith("YAML is not parseable")
    assert library.list() == []
