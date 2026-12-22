"""``agent_sdk.background_tasks`` serves the ``background_job_chats`` owner's names.

Which session gets background jobs, and what its session start stated, lives in
``agent_sdk.background_job_chats``. Every caller and test keeps importing and patching
those names through ``background_tasks`` (``kiro_crew._facade_mirror``), so a patch there
has to reach the owner's own readers and be undone in both modules.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from kiro_crew import _facade_mirror
from kiro_crew.agent_sdk import background_job_chats as owner
from kiro_crew.agent_sdk import background_tasks as bt

pytestmark = pytest.mark.xdist_group(name="background_tasks_facade")

_OWNER = "kiro_crew.agent_sdk.background_job_chats"


def _defined(path: Path) -> set[str]:
    """The names *path* defines at its top: functions and assigned names."""
    found: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found |= {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return found


def _type_checking_names(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for sub in node.body:
                if isinstance(sub, ast.ImportFrom) and sub.module == _OWNER:
                    found |= {alias.name for alias in sub.names}
    return found


def test_the_facade_serves_each_name_the_owner_defines() -> None:
    assert vars(bt)[_facade_mirror.INDEX_ATTRIBUTE].owners == (_OWNER,)
    names = _defined(Path(owner.__file__))
    assert {"chat_gets_jobs", "contract_jobs_on", "_STARTED_WITH_JOBS"} <= names
    assert not [name for name in sorted(names) if getattr(bt, name) is not getattr(owner, name)]
    # mypy reads the facade's names from this block alone.
    assert names - {"logger"} == _type_checking_names(Path(bt.__file__))


def test_a_patch_through_the_facade_reaches_the_owners_readers() -> None:
    start = owner.chat_gets_jobs
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bt, "_STARTED_WITH_JOBS", {"chat:a": True})
        patch.setattr(bt, "chat_gets_jobs", lambda *_a, **_k: False)
        assert owner.session_jobs_record("chat:a") is True
        assert owner.chat_gets_jobs is bt.chat_gets_jobs is not start
    assert owner.chat_gets_jobs is bt.chat_gets_jobs is start
    assert owner.session_jobs_record("chat:a") is None
