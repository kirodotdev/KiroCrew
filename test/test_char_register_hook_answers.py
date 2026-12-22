"""Characterization: what ``register_hook`` answers, refusing and admitting.

Event-routing plan, Phase 0 (contract row "register_hook"). A later adapter that
routes ``register_hook`` through a new core must give an agent these same answers.
Pinned as ``main`` answers today:

* a blank ``hook_id`` is refused by the schema check before the tool body runs
  (``ValidationError``, ``hook_id: required``): the body's own
  ``"Error: hook_id is required"`` line is unreachable from a blank value;
* a caller ``_resolve_session_key_strict`` cannot name is NOT refused: it is the
  legacy Global caller the code keeps on purpose ("Unidentified legacy Global
  callers retain their existing explicit Global behavior", ``mcp_tools/control.py``),
  so the hook is registered as ``hook:<id>``;
* an Incognito or Temporary caller is refused with one fixed line and nothing is
  written to ``hooks.json``.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew.execution_context import bind_session_execution, execution_for_store
from kiro_crew.mcp_tools import control
from kiro_crew.validation import ValidationError


@pytest.fixture(autouse=True)
def _no_sel():
    with patch.object(control.mcp_core, "sel", return_value=MagicMock()):
        yield


def _hooks_path():
    return control.mcp_core.config_dir() / "hooks.json"


def _hooks_file_bytes() -> bytes | None:
    path = _hooks_path()
    return path.read_bytes() if path.exists() else None


def test_a_blank_hook_id_is_refused_by_the_schema_check() -> None:
    before = _hooks_file_bytes()
    with pytest.raises(ValidationError, match="hook_id: required"):
        control.register_hook("register_hook", {"hook_id": "  ", "context_summary": "x"})
    assert _hooks_file_bytes() == before


def test_an_unidentified_caller_registers_a_global_hook() -> None:
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=""):
        result = control.register_hook(
            "register_hook", {"hook_id": "review:pr-1", "context_summary": "wait for review"}
        )
    lines = result.splitlines()
    assert lines[0] == "Hook registered: review:pr-1"
    assert lines[1] == "Session key: hook:review:pr-1"
    assert lines[2].startswith("Webhook URL: ") and lines[2].endswith("/api/hooks/agent")
    entry = json.loads(_hooks_path().read_text(encoding="utf-8"))["review:pr-1"]
    assert entry["session_key"] == "hook:review:pr-1"
    assert entry["context_summary"] == "wait for review"


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
def test_an_incognito_or_temporary_caller_is_refused(mode: str) -> None:
    key = f"dashboard:char-{mode}"
    bind_session_execution(key, execution_for_store("", memory_mode=mode))
    before = _hooks_file_bytes()
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=key):
        result = control.register_hook(
            "register_hook", {"hook_id": "review:pr-1", "context_summary": "DO NOT PERSIST"}
        )
    assert result == "Error: hook registration is disabled for Incognito and Temporary sessions"
    assert _hooks_file_bytes() == before
