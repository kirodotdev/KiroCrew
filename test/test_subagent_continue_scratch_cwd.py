"""``spawn_continue`` of a run spawned without a cwd is not refused.

Such a run records its own per-run scratch directory,
``workspace_root()/subagent_<id>``, as its cwd, and that directory is reclaimed
when the run ends. Forwarding the gone path made every follow-up fail with
"cwd does not exist". The scratch directory was never a project, so
``recorded_cwd`` omits it and the follow-up goes where a spawn without a cwd
goes. Any other missing path is still forwarded, so ``spawn`` refuses it.

While that directory is still on disk (the gateway stopped with the run in
flight, or the run left a file in it) it is forwarded, and the spawn gate admits
it through ``conversation_run_dir``: only a path that resolves to exactly the
directory derived from the conversation's key, which the gate then starts the
follow-up in. A neighbour that shares its prefix, a path that climbs out of it,
a link planted at its name and another conversation's directory get no answer,
so the gate's allowlist refusal stands.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from conftest import make_dir_link
from kiro_crew import session_work_dir
from kiro_crew.subagent import SubagentManager


def _mgr() -> SubagentManager:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions._pool_cwd = ""
    return SubagentManager(sessions=sessions, ctx_builder=MagicMock())


@pytest.fixture
def workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(root))
    return root.resolve()


def _record(monkeypatch: pytest.MonkeyPatch, state: dict) -> None:
    monkeypatch.setattr("kiro_crew.subagent.read_state", lambda _id: state)


def test_the_runs_own_reclaimed_scratch_dir_is_omitted(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    _record(monkeypatch, {"cwd": str(workspace / "subagent_abc123")})
    assert _mgr().recorded_cwd("abc123") == ""


def test_a_kept_runs_scratch_dir_under_its_conversation_key_is_omitted(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    _record(
        monkeypatch,
        {"cwd": str(workspace / "subagent_keep1"), "conversation_key": "subagent:keep1"},
    )
    assert _mgr().recorded_cwd("keep1") == ""


def test_a_scratch_dir_that_still_exists_is_kept(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    live = workspace / "subagent_abc123"
    live.mkdir()
    _record(monkeypatch, {"cwd": str(live)})
    assert _mgr().recorded_cwd("abc123") == str(live)


@pytest.mark.parametrize(
    "name",
    [
        "subagent_other9",  # another run's scratch dir: not this run's own
        "my-project",  # a project that was deleted
    ],
)
def test_any_other_missing_path_is_still_forwarded(
    monkeypatch: pytest.MonkeyPatch, workspace: Path, name: str
) -> None:
    gone = workspace / name
    _record(monkeypatch, {"cwd": str(gone)})
    assert _mgr().recorded_cwd("abc123") == str(gone)


KEY = "subagent:abc123"


def test_the_conversations_own_run_dir_answers_its_resolved_path(workspace: Path) -> None:
    own = workspace / "subagent_abc123"
    own.mkdir()
    assert session_work_dir.conversation_run_dir(str(own), KEY) == os.path.realpath(own)


def test_the_own_run_dir_spelled_through_a_linked_workspace_answers_the_real_path(
    workspace: Path, tmp_path: Path
) -> None:
    own = workspace / "subagent_abc123"
    own.mkdir()
    spelled = tmp_path / "ws-link"
    make_dir_link(spelled, workspace)
    assert session_work_dir.conversation_run_dir(
        str(spelled / "subagent_abc123"), KEY
    ) == os.path.realpath(own)


@pytest.mark.parametrize(
    "name",
    [
        "subagent_abc123-notes",  # shares the own directory's name as a prefix
        "subagent_abc123/inner",  # inside the own directory
        "subagent_other9",  # another conversation's run directory
        "my-project",  # a project that merely sits in the workspace
    ],
)
def test_an_existing_path_that_only_starts_like_the_own_run_dir_gets_no_answer(
    workspace: Path, name: str
) -> None:
    (workspace / "subagent_abc123").mkdir()
    other = workspace / name
    other.mkdir(exist_ok=True)
    assert session_work_dir.conversation_run_dir(str(other), KEY) == ""


def test_a_path_that_climbs_out_of_the_own_run_dir_gets_no_answer(
    workspace: Path, tmp_path: Path
) -> None:
    (workspace / "subagent_abc123").mkdir()
    (tmp_path / "outside").mkdir()
    climbing = workspace / "subagent_abc123" / ".." / ".." / "outside"
    assert session_work_dir.conversation_run_dir(str(climbing), KEY) == ""


def test_a_link_planted_at_the_own_run_dirs_name_gets_no_answer(
    workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    planted = workspace / "subagent_abc123"
    make_dir_link(planted, outside)
    assert session_work_dir.conversation_run_dir(str(planted), KEY) == ""


def test_an_own_run_dir_that_is_gone_gets_no_answer(workspace: Path) -> None:
    assert session_work_dir.conversation_run_dir(str(workspace / "subagent_abc123"), KEY) == ""


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("dashboard:chat-1", "dashboard_chat-1"),  # a chat's long-lived directory
        ("cron:job:run", "cron_job_run"),  # another one-run directory
        ("", "subagent_abc123"),  # no conversation at all
    ],
)
def test_a_key_that_is_not_a_subagent_conversations_gets_no_answer(
    workspace: Path, key: str, name: str
) -> None:
    derived = workspace / name
    derived.mkdir()
    assert session_work_dir.conversation_run_dir(str(derived), key) == ""


def test_a_relative_or_empty_path_gets_no_answer(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    (workspace / "subagent_abc123").mkdir()
    # From the workspace, the relative name would resolve to the run directory.
    monkeypatch.chdir(workspace)
    assert session_work_dir.conversation_run_dir("", KEY) == ""
    assert session_work_dir.conversation_run_dir("subagent_abc123", KEY) == ""
