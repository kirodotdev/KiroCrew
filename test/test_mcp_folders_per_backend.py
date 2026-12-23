"""The bound on chat folders is each backend's own, counted by the folders in use there.

A shared folder server answers ``roots/list`` with every chat folder it served, at most
``_MAX_SEEN_FOLDERS``. A full backend makes room from a folder no chat attached to *it* is
in, and only a folder it cannot place is left out and counted there. The number of chats an
engine takes (``agent.chat_runtime_sharing_max_sessions``) is another bound.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _make_backend
from test_mcp_folder_scope import _caller, _fresh_folders, _shared_crew_off

from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import folder_scope

__all__ = ["_fresh_folders", "_shared_crew_off"]


async def _join(backend: Any, root: Path, *names: str) -> None:
    for name in names:
        folder = root / name
        folder.mkdir(exist_ok=True)
        folder_scope.record_session_folder(f"dashboard:{name}", str(folder))
        await backend.attach_stub(f"stub-{name}")
        await caller_scope.note_caller(backend, f"stub-{name}", _caller(f"dashboard:{name}"))
        caller_scope._attached_union(backend)


def _served(backend: Any) -> list[str]:
    return [Path(f).name for f in caller_scope.state(backend).seen_folders]


@pytest.mark.asyncio
async def test_rf_ast_b07_folders_in_use_are_counted_per_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(caller_scope, "_MAX_SEEN_FOLDERS", 2)
    full, other = _make_backend(), _make_backend()
    await _join(full, tmp_path, "a", "b")
    # Chat a leaves the first server and works on the other: in use there, not here.
    await full.detach_stub("stub-a")
    await _join(other, tmp_path, "a")
    await _join(full, tmp_path, "c")
    assert _served(full) == ["b", "c"] and _served(other) == ["a"]
    # Every folder of the full one is in use now: the next is left out there alone.
    await _join(full, tmp_path, "d")
    await _join(other, tmp_path, "d")
    assert _served(full) == ["b", "c"] and _served(other) == ["a", "d"]
    assert caller_scope.state(full).folders_left_out >= 1
    assert caller_scope.state(other).folders_left_out == 0
