"""The ``agent_root`` fixture the subagent persistence tests share.

``test_subagent_persistence.py`` and its ``_spawn_lifecycle`` and ``_orphans`` siblings
request ``agent_root``: a subagent registry below the test's ``tmp_path``, patched in as
``kiro_crew.subagent_persistence._SUBAGENTS_DIR`` for the test's duration. It is declared
``name="agent_root"`` on ``agent_root_fixture``, so no test parameter shadows the import.

``proc_inode_built_late`` is shared with the leaked-process continuation tests.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import patch

import pytest


@pytest.fixture(name="agent_root")
def agent_root_fixture(tmp_path, monkeypatch):
    """Point persistence at a registry below this test's temp directory."""
    root = tmp_path / "subagents"
    root.mkdir()
    monkeypatch.setattr("kiro_crew.subagent_persistence._SUBAGENTS_DIR", root)
    return root


class _ProcInodeBuiltLate:
    """``os`` with ``/proc/<pid>`` stamped an hour from now, as procfs stamps a late first lookup."""

    def __init__(self, pid: int) -> None:
        self._path = f"/proc/{pid}"

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)

    def stat(self, path: object, *args: object, **kwargs: object) -> object:
        if os.fspath(path) == self._path:
            return SimpleNamespace(st_ctime=time.time() + 3600)
        return os.stat(path, *args, **kwargs)


@contextlib.contextmanager
def proc_inode_built_late(pid: int) -> Iterator[None]:
    """Make ``/proc/<pid>`` look first looked up long after *pid* started and was recorded.

    procfs stamps a ``/proc/<pid>`` inode's ``st_ctime`` when it builds the inode:
    at the first lookup of the pid, and again after its dentry is reclaimed. Patched
    where the sub-agent manager's functions resolve ``os`` (``kiro_crew.subagent``).
    """
    with patch("kiro_crew.subagent.os", _ProcInodeBuiltLate(pid)):
        yield
