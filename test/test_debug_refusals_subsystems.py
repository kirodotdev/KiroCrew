"""``debug_refusals`` lists sub-agent admission, MCP server policy and session-tool refusals.

Each of these refusers writes one ``tool_invocation`` row under an outcome of its own,
naming the refused caller's session (for a spawn, the parent's), with its reason in
``error`` or ``metadata.reason`` when it has one. These tests drive the real refusing
code into a real SEL log and read it back, so the outcome the reader takes is the one
its refuser writes, and the refusal is listed once, under that session.
"""

from __future__ import annotations

import asyncio
import os
import re
import types
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import subagent_continuable_helpers
from mcp_shared_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _framing_undetected,
    _LoopHarness,
    _tools_call_with_caller,
)

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew import mcp_core
from kiro_crew import sel as sel_mod
from kiro_crew import subagent_backend_guards as guards
from kiro_crew.dashboard.handlers import debug as mod
from kiro_crew.dashboard.session_control_parts import session_create_guards
from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_tools import sessions as session_tools
from kiro_crew.subagent import SubagentManager
from kiro_crew.taskq.store import TaskStoreUnavailable

SESSION = "dashboard:chat-caller"


@pytest.fixture
def log(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> sel_mod.SecurityEventLog:
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    log = sel_mod.SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    return log


def _only_refusal() -> dict[str, Any]:
    got = mod._read_refusals(keys={SESSION}, since_ts=None, limit=50)
    assert len(got["refusals"]) == 1, got["refusals"]
    entry = got["refusals"][0]
    assert entry["session"] == SESSION
    # Its reason is no gate's wording, so the keyword classifier never reads it.
    assert entry["class"] == "unclassified"
    return entry


def _spawn_config(monkeypatch: pytest.MonkeyPatch, roots: list[str]) -> None:
    monkeypatch.setattr("kiro_crew.subagent.Stats", MagicMock())
    cfg = MagicMock()
    cfg.agent.spawn_min_memory_gb = 0
    cfg.agent.subagent_cwd_allowed_roots = roots
    # A bare mock answers every flag as set, which reads as a config that did not parse.
    cfg._base_unreadable = cfg._overlay_unreadable = cfg._config_layer_unread = False
    monkeypatch.setattr("kiro_crew.subagent.KiroCrewConfig.load", lambda *_a, **_k: cfg)


@pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")
def test_a_blank_spawn_task_is_listed_under_the_parent_session(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.subagent.sel", lambda: log)

    info = subagent_continuable_helpers._manager().spawn(task="", parent_session_key=SESSION)

    assert info is not None and info.done
    entry = _only_refusal()
    assert entry["outcome"] == "rejected_empty_task"
    assert entry["tool"] == "spawn_run"
    assert entry["reason"] == ""


@pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")
def test_a_spawn_refused_for_its_isolate_is_listed_with_its_reason(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr("kiro_crew.subagent.sel", lambda: log)
    _spawn_config(monkeypatch, [os.path.dirname(str(tmp_path))])

    info = subagent_continuable_helpers._manager().spawn(
        "t", cwd=str(tmp_path), isolate="branch", parent_session_key=SESSION
    )

    assert info is not None and info.done and "isolate must be 'worktree'" in info.error
    entry = _only_refusal()
    assert entry["outcome"] == "rejected_invalid_isolate"
    assert entry["reason"] == "isolate must be 'worktree'"


@pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")
def test_a_cwd_refusal_naming_a_profile_root_stays_unclassified_with_its_reason(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A root's name is no governance wording: ``profile`` in it must not class the row."""
    monkeypatch.setattr("kiro_crew.subagent.sel", lambda: log)
    root = tmp_path / "profile-service"
    elsewhere = tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    _spawn_config(monkeypatch, [str(root)])

    info = subagent_continuable_helpers._manager().spawn(
        "t", cwd=str(elsewhere), parent_session_key=SESSION
    )

    assert info is not None and info.done
    entry = _only_refusal()
    assert entry["outcome"] == "rejected_invalid_cwd"
    assert entry["reason"].startswith("cwd is not under any allowed root")
    assert "profile-service" in entry["reason"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")
async def test_a_spawn_the_task_store_refused_is_listed_with_the_stores_error(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store's error is the reason, and its ``timed out`` classes nothing."""
    monkeypatch.setattr("kiro_crew.subagent.sel", lambda: log)
    manager = subagent_continuable_helpers._manager()
    await manager.wait_taskq_ready()

    def unwritable(*_args: Any, **_kwargs: Any) -> None:
        raise TaskStoreUnavailable("disk write timed out")

    monkeypatch.setattr(manager._taskq, "accept_one", unwritable)
    monkeypatch.setattr(SubagentManager, "_run", AsyncMock())

    info = manager.spawn("t", parent_session_key=SESSION)

    assert info is not None and info.done and info.id not in manager._agents
    entry = _only_refusal()
    assert entry["outcome"] == "refused_task_store"
    assert entry["tool"] == "spawn_run"
    assert "disk write timed out" in entry["reason"]


@pytest.mark.parametrize(
    "policy,outcome,reason",
    [
        pytest.param(
            mcp_shared.ToolPolicy(frozenset(), "policy_unreadable"),
            "rejected_policy_unresolved",
            "managedToolPolicy.unresolved:policy_unreadable",
            id="unresolved",
        ),
        pytest.param(
            mcp_shared.ToolPolicy(frozenset({"echo"}), ""),
            "rejected_excluded",
            "managedToolPolicy.exclude",
            id="excluded",
        ),
        pytest.param(
            mcp_shared.ToolPolicy(
                frozenset(),
                "",
                included=types.MappingProxyType({"test-server": frozenset({"other"})}),
            ),
            "rejected_not_included",
            "managedToolPolicy.honourToolRefs",
            id="not_included",
        ),
    ],
)
def test_an_mcp_policy_refusal_is_listed_under_the_calling_session_with_its_reason(
    log: sel_mod.SecurityEventLog,
    monkeypatch: pytest.MonkeyPatch,
    policy: Any,
    outcome: str,
    reason: str,
) -> None:
    ran: list[str] = []
    harness = _LoopHarness(monkeypatch, lambda n, a: ran.append(n) or "ok")
    monkeypatch.setattr(mcp_shared, "sel", lambda: log)
    monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", lambda *a, **k: policy)
    try:
        harness.send(_tools_call_with_caller(1, "echo", SESSION))
        assert harness.wait_for(lambda: len(harness.responses) >= 1)
    finally:
        harness.close()

    assert ran == []
    entry = _only_refusal()
    assert entry["outcome"] == outcome
    assert entry["tool"] == "echo"
    assert entry["reason"] == reason


def test_a_bad_chat_session_key_is_listed_under_the_calling_session(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", SESSION)
    monkeypatch.setattr(mcp_core, "sel", lambda: log)
    monkeypatch.setattr(session_tools, "_owner_history_refusal", lambda _key, _reads="": "")

    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "a/../b"})

    assert "Invalid session_key" in out
    entry = _only_refusal()
    assert entry["outcome"] == "rejected_bad_key"
    assert entry["tool"] == "get_chat_session"
    assert entry["reason"] == ""


@pytest.mark.parametrize(
    "metadata,outcome",
    [
        pytest.param({"memory_mode": "incognito"}, "refused_incognito", id="incognito"),
        pytest.param({"workspace": "beta"}, "denied_cross_workspace", id="cross_workspace"),
    ],
)
def test_a_chat_session_read_refused_for_its_transcript_is_listed(
    log: sel_mod.SecurityEventLog,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    metadata: dict[str, str],
    outcome: str,
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", SESSION)
    monkeypatch.setattr(mcp_core, "sel", lambda: log)
    monkeypatch.setattr(session_tools, "_owner_history_refusal", lambda _key, _reads="": "")
    transcripts = ConversationLog(base_dir=tmp_path / "sessions")
    transcripts.append("dashboard_chat-other", "user", "not yours to read")
    transcripts.update_metadata("dashboard_chat-other", metadata)

    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-other"})

    assert "not yours to read" not in out
    entry = _only_refusal()
    assert entry["outcome"] == outcome
    assert entry["tool"] == "get_chat_session"
    assert entry["reason"] == ""


def test_a_private_memory_crew_read_is_listed_with_its_reason(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    import kiro_crew.member_memory_auth as member_memory_auth

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", SESSION)
    monkeypatch.setattr(mcp_core, "sel", lambda: log)
    monkeypatch.setattr(session_tools, "_owner_history_refusal", lambda _key, _reads="": "")
    monkeypatch.setattr(
        member_memory_auth, "private_memory_store_for_session", lambda _key: "member-store-x"
    )

    out = mcp_core._call_tool_inner(
        "get_chat_session", {"session_key": "dashboard:1", "crew": "peer"}
    )

    assert out.startswith("Access denied: a private-memory session")
    entry = _only_refusal()
    assert entry["outcome"] == "denied_private_memory"
    assert entry["reason"] == out


def test_a_session_create_refused_for_its_guards_is_listed_with_its_reason(
    log: sel_mod.SecurityEventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        session_create_guards, "_judge", lambda *_a: ("dev", (guards.GUARD_HOOK,), False)
    )

    with pytest.raises(SessionControlError):
        asyncio.run(
            session_create_guards.judge_create_backend(SESSION, (None, ""), "", "codex", None)
        )

    entry = _only_refusal()
    assert entry["outcome"] == "rejected_create"
    assert entry["tool"] == "session_create"
    assert entry["reason"] == guards.REFUSED_REASON


#: The modules, under ``src/kiro_crew``, that write the outcomes the reader takes.
_REFUSERS = (
    "subagent_manager/admission/gate.py",
    "subagent_parts/admission_surface.py",
    "subagent_backend_guards.py",
    "mcp_shared_dispatch.py",
    "mcp_tools/sessions.py",
    "dashboard/session_control_parts/session_create_guards.py",
)


def test_each_listed_outcome_is_one_a_refuser_writes() -> None:
    """The outcomes the tests above do not drive are pinned to their refuser's source."""
    package = Path(mod.__file__).resolve().parents[2]
    text = "".join((package / rel).read_text(encoding="utf-8") for rel in _REFUSERS)
    missing = [
        o
        for o in sorted(mod.SUBSYSTEM_OUTCOMES)
        if not re.search(rf'outcome\s*=\s*"{re.escape(o)}"', text)
    ]
    assert missing == []


def test_a_cancelled_approval_stays_out() -> None:
    """An approval still pending when its session is cancelled is no policy refusal."""
    assert "rejected_on_cancel" not in mod.SUBSYSTEM_OUTCOMES
