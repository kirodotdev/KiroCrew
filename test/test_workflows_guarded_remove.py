"""Removing a saved workflow only while it still reads as the caller saw it.

``remove_if_unchanged`` is what a ``workflow.save`` change card's Undo reaches: the
check and the tombstone share the definition lock, so a revision saved since is kept.
"""

from __future__ import annotations

import pytest

from kiro_crew.workflows import library as workflow_library
from kiro_crew.workflows.guarded_remove import remove_if_unchanged
from kiro_crew.workflows.library import WorkflowDefinitionLibrary
from kiro_crew.workflows.service import WorkflowService

SOURCE_V1 = (
    'META = {"name": "investigate", "description": "Find the cause"}\n'
    "async def workflow(ctx):\n"
    "    ctx.log('hi')\n"
    "    return 1\n"
)
SOURCE_V2 = SOURCE_V1.replace("ctx.log('hi')", "ctx.log('revision two')")


class _NoSessions:
    """The service under test never opens a session."""


@pytest.fixture(autouse=True)
def _no_builtin_workflows(tmp_path, _floor_monkeypatch):
    """The library folder is the only tier these tests read."""
    _floor_monkeypatch.setattr(workflow_library, "BUILTIN_WORKFLOWS_DIR", tmp_path / "no-builtins")


def _service(tmp_path) -> WorkflowService:
    return WorkflowService(
        sessions=_NoSessions(),
        persist=False,
        definition_library=WorkflowDefinitionLibrary(tmp_path / "lib"),
    )


def _at_revision(revision: int):
    return lambda definition: definition.get("revision") == revision


def test_a_workflow_still_at_the_saved_revision_is_removed(tmp_path):
    svc = _service(tmp_path)
    saved = svc.save_definition(SOURCE_V1, name="Investigate", slug="investigate")["definition"]
    out = remove_if_unchanged(svc, saved["id"], expected_id=saved["id"], still=_at_revision(1))
    assert out.get("ok") is True
    assert svc.get_definition(saved["id"]) is None


def test_a_revision_saved_since_is_kept(tmp_path):
    svc = _service(tmp_path)
    saved = svc.save_definition(SOURCE_V1, name="Investigate", slug="investigate")["definition"]
    assert svc.update_definition(saved["id"], source=SOURCE_V2, expected_revision=1)["ok"]
    out = remove_if_unchanged(svc, saved["id"], expected_id=saved["id"], still=_at_revision(1))
    assert out == {"ok": False, "changed": True}
    assert svc.get_definition(saved["id"])["revision"] == 2


def test_a_ref_that_reaches_no_workflow_gets_the_removes_own_answer(tmp_path):
    svc = _service(tmp_path)
    out = remove_if_unchanged(svc, "missing", expected_id="missing", still=_at_revision(1))
    assert out == svc.remove_definition("missing", expected_id="missing")
    assert out.get("changed") is None
