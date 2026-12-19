"""Main's own tests for ``test_mcp_work_checks.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import mcp_core, mcp_work
from kiro_crew.skills import _BUILTIN_SKILLS_DIR

SCRIPTS = Path(_BUILTIN_SKILLS_DIR) / "goal-conductor" / "scripts"


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def caller(monkeypatch):
    """A strict caller the gateway's ledger gate admits."""
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-x")
    seen: list[str] = []

    def _admit(path, **kwargs):
        seen.append(path)
        return {"conductor": {}, "items": []}

    monkeypatch.setattr(mcp_work, "_get", _admit)
    return seen


@pytest.fixture
def argvs(monkeypatch):
    """Record every argv the evaluator runs; answer each as green."""
    seen: list[list[str]] = []

    def _fake_run(argv, **kwargs):
        assert kwargs.get("shell", False) is False
        seen.append(list(argv))
        return _Proc(0, "all checks passed")

    mod = mcp_work._skill_script("accept_eval")
    monkeypatch.setattr(mod.subprocess, "run", _fake_run)
    return seen


def _call(name: str, args: dict) -> str:
    return mcp_work._call_tool_inner(name, mcp_work._validate_args(name, args))


def test_no_advertised_field_carries_a_command_or_path_to_run():
    """``items`` is a document to judge and ``item_id`` names one ledger item.
    Neither is a command, an argv or a path to run."""
    defs = {t["name"]: t for t in mcp_work._list_tools()}
    assert set(defs["accept_eval"]["inputSchema"]["properties"]) == {"items", "item_id"}
