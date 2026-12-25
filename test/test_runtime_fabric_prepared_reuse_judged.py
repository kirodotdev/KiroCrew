"""A warm worker's conversation made ahead is judged, and every primitive call is seen.

``_WorkflowSessionWorker.prepare_reuse`` makes the next step's conversation while no
task waits on it; ``reset`` then judges it (``judge_step_session``) at the step's
start, before its first prompt, as the unprepared swap is judged. Main's site scan
(``test_spawn_backend_positions._call_sites``) keys a site by the name a call is made
through, so a primitive called through a local alias of ``getattr(x, "<name>")`` is a
site it cannot see; the files holding the runtime fabric's site rows call each
primitive by its own name.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
import runtime_fabric_backend_sites
from test_spawn_backend_positions import _PRIMITIVES
from test_workflow_pool_prepare_ahead import _Sessions

from kiro_crew.workflows import agent_pool
from kiro_crew.workflows.agent_pool import _WorkflowSessionWorker


@pytest.fixture
def judged(monkeypatch: pytest.MonkeyPatch) -> list:
    calls: list = []

    async def configured(self: Any) -> int:
        return 0

    async def judge(sessions: Any, key: str, provider: Any, **kwargs: Any) -> None:
        sessions.order.append("judge")
        calls.append(key)

    monkeypatch.setattr(_WorkflowSessionWorker, "_configured_delete_delay", configured)
    monkeypatch.setattr(agent_pool, "judge_step_session", judge)
    return calls


@pytest.mark.asyncio
async def test_a_prepared_conversation_is_judged_once_after_it_is_made(judged):
    sessions = _Sessions()
    worker = _WorkflowSessionWorker(sessions, key="wf-pool:r:0", agent=None, model=None, cwd=None)
    await worker.start()
    assert await worker.prepare_reuse()
    # Made ahead, not judged ahead: the configuration is judged as the step starts.
    assert judged == []
    await worker.reset()
    assert sessions.order == ["end_children", "new_conversation", "judge"]
    assert judged == ["wf-pool:r:0"]


def _primitive_of(value: ast.AST) -> str | None:
    for node in ast.walk(value):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in _PRIMITIVES
        ):
            return str(node.args[1].value)
    return None


def _aliased_calls(path: Path) -> list[tuple[str, str, int]]:
    """``(function, primitive, line)`` of each call made through a getattr alias."""
    found = []
    for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        aliases: dict[str, str] = {}
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                primitive = _primitive_of(node.value)
                if isinstance(target, ast.Name) and primitive is not None:
                    aliases[target.id] = primitive
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in aliases:
                    found.append((fn.name, aliases[node.func.id], node.lineno))
    return found


def test_the_fabric_site_files_call_each_primitive_by_its_own_name():
    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    files = sorted({site[0] for site in runtime_fabric_backend_sites.FABRIC_SITES})
    assert "workflows/agent_pool.py" in files
    hidden = {rel: calls for rel in files if (calls := _aliased_calls(root / rel))}
    assert hidden == {}, "a primitive called through an alias is a site the scan cannot see"
