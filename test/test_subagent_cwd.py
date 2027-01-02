"""Tests for the ``spawn_run`` ``cwd`` parameter.

``validate_cwd`` (absolute, exists, realpath, allowlist, symlinks, disabled feature), and
``SubagentManager.spawn``: an invalid cwd returns a done ``SubagentInfo`` with ``error`` and a
``rejected_invalid_cwd`` SEL event without taking a slot; a valid one is stored resolved.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import crewmate_worktree, platform_compat, sandbox_plan
from kiro_crew import subagent_backend_guards as backend_guards
from kiro_crew.config import live, load_memo
from kiro_crew.config.loader import (
    KiroCrewConfig,
    _invalidate_config_cache,
    config_local_path,
    config_path,
)
from kiro_crew.config.sections_agent_fields import DEFAULT_CWD_ALLOWED_ROOTS
from kiro_crew.spawn_warm import warm_project_agents_for_spawn
from kiro_crew.subagent import SubagentManager, validate_cwd
from kiro_crew.subagent_worktree import prepare_run_worktree
from kiro_crew.testing.links import make_dir_link
from kiro_crew.workflows.agent_exec import WorkflowSpawnRefused, vet_step_spawn

# ``SubagentManager.spawn`` refuses -- registering no task -- while the host
# looks short of memory, which is the runner's state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

# validate_cwd helper


class TestValidateCwd:
    """``validate_cwd`` is the single validation surface for the cwd parameter."""

    def test_empty_cwd_returns_empty_no_error(self) -> None:
        """Empty cwd is the default — allowed without regard to roots."""
        resolved, err = validate_cwd("", ["~/workspace"])
        assert resolved == ""
        assert err == ""

    def test_empty_allowed_roots_rejects_non_empty_cwd(self, tmp_path: Path) -> None:
        """With no allowed roots configured, any cwd is rejected (fails-closed)."""
        resolved, err = validate_cwd(str(tmp_path), [])
        assert resolved == ""
        assert "disabled" in err

    def test_relative_cwd_rejected(self) -> None:
        """Relative paths are ambiguous and rejected."""
        resolved, err = validate_cwd("relative/path", ["~/workspace"])
        assert resolved == ""
        assert "absolute" in err

    def test_nonexistent_cwd_rejected(self, tmp_path: Path) -> None:
        """Non-existent path is rejected (subprocess.Popen would fail cryptically)."""
        resolved, err = validate_cwd(str(tmp_path / "does-not-exist"), [str(tmp_path)])
        assert resolved == ""
        assert "does not exist" in err or "not a directory" in err

    def test_cwd_that_is_a_file_rejected(self, tmp_path: Path) -> None:
        """A file path is not a valid cwd."""
        f = tmp_path / "file.txt"
        f.write_text("x")
        resolved, err = validate_cwd(str(f), [str(tmp_path)])
        assert resolved == ""
        assert "directory" in err

    def test_valid_cwd_under_allowed_root_accepted(self, tmp_path: Path) -> None:
        """Happy path: valid absolute dir under an allowed root."""
        (tmp_path / "project").mkdir()
        resolved, err = validate_cwd(str(tmp_path / "project"), [str(tmp_path)])
        assert err == ""
        assert resolved == os.path.realpath(str(tmp_path / "project"))

    def test_cwd_outside_allowed_roots_rejected(self, tmp_path: Path) -> None:
        """A valid directory outside the allowlist is rejected."""
        other = tmp_path / "other"
        other.mkdir()
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        resolved, err = validate_cwd(str(other), [str(allowed)])
        assert resolved == ""
        assert "not under any allowed root" in err

    def test_directory_alias_target_outside_allowlist_rejected(self, tmp_path: Path) -> None:
        """A directory alias outside the allowlist is rejected after realpath."""
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        secret = tmp_path / "secret"
        secret.mkdir()
        link = allowed / "link"
        platform_compat.symlink_or_junction(secret, link)
        resolved, err = validate_cwd(str(link), [str(allowed)])
        assert resolved == ""
        assert "not under any allowed root" in err

    def test_directory_alias_target_inside_allowlist_accepted(self, tmp_path: Path) -> None:
        """A directory alias inside the allowlist resolves to its realpath."""
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        real = allowed / "real"
        real.mkdir()
        link = allowed / "link"
        platform_compat.symlink_or_junction(real, link)
        resolved, err = validate_cwd(str(link), [str(allowed)])
        assert err == ""
        assert resolved == os.path.realpath(str(real))

    def test_tilde_expanded_in_allowed_roots(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``~`` in allowed_roots expands via ``expanduser``."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        project = tmp_path / "ws" / "proj"
        project.mkdir(parents=True)
        resolved, err = validate_cwd(str(project), ["~/ws"])
        assert err == ""
        assert resolved == os.path.realpath(str(project))

    def test_tilde_expanded_in_cwd(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``~`` in cwd argument expands via ``expanduser``."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        project = tmp_path / "proj"
        project.mkdir()
        resolved, err = validate_cwd("~/proj", [str(tmp_path)])
        assert err == ""
        assert resolved == os.path.realpath(str(project))

    def test_cwd_equals_allowed_root_accepted(self, tmp_path: Path) -> None:
        """Cwd exactly matching an allowed root (not just a subdirectory) is accepted."""
        resolved, err = validate_cwd(str(tmp_path), [str(tmp_path)])
        assert err == ""
        assert resolved == os.path.realpath(str(tmp_path))

    def test_prefix_without_separator_not_treated_as_under_root(
        self,
        tmp_path: Path,
    ) -> None:
        """``/tmp/allow-extra`` must not match root ``/tmp/allow`` (prefix gotcha)."""
        allow = tmp_path / "allow"
        allow.mkdir()
        sibling = tmp_path / "allow-extra"
        sibling.mkdir()
        resolved, err = validate_cwd(str(sibling), [str(allow)])
        assert resolved == ""
        assert "not under any allowed root" in err

    def test_filesystem_root_entry_admits_a_directory_below_it(self, tmp_path: Path) -> None:
        """A filesystem-root entry (``/``, or the drive root on Windows) admits its subtree."""
        (tmp_path / "project").mkdir()
        real_project = os.path.realpath(str(tmp_path / "project"))
        root = Path(real_project).anchor
        resolved, err = validate_cwd(real_project, [root])
        assert err == ""
        assert resolved == real_project


class TestCwdRootBoundary:
    """``validate_cwd``'s boundary (``sandbox_plan.path_within``) under both separators.

    The cases swap ``sandbox_plan``'s ``os`` for an ``ntpath``- or
    ``posixpath``-backed namespace, so both shapes are checked on any host.
    """

    @pytest.mark.parametrize(
        ("path", "root", "windows", "expected"),
        [
            ("H:\\REPL\\project", "H:\\", True, True),
            ("H:\\", "H:\\", True, True),
            ("H:\\REPL", "H:\\REPL", True, True),
            ("H:\\REPL\\project", "H:\\REPL", True, True),
            ("H:\\REPL-extra", "H:\\REPL", True, False),
            ("G:\\REPL", "H:\\", True, False),
            ("/srv/project", "/", False, True),
            ("/srv/project", "/srv", False, True),
            ("/srv-extra", "/srv", False, False),
        ],
    )
    def test_boundary(
        self,
        monkeypatch: pytest.MonkeyPatch,
        path: str,
        root: str,
        windows: bool,
        expected: bool,
    ) -> None:
        """A root that already ends in the separator is not given a second one."""
        flavour = ntpath if windows else posixpath
        monkeypatch.setattr(
            sandbox_plan, "os", types.SimpleNamespace(path=flavour, sep=flavour.sep)
        )
        assert sandbox_plan.path_within(path, root) is expected


# SubagentManager.spawn integration — cwd is threaded onto SubagentInfo


def _mock_sessions() -> MagicMock:
    """Minimal mock so ``spawn()`` can run without touching real providers."""
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_or_create = MagicMock()
    sessions.release = MagicMock()
    sessions.reset = MagicMock()
    sessions.record_success = MagicMock()
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_approval_policy = MagicMock(return_value="")
    return sessions


def _mock_ctx_builder_auto_spawn() -> MagicMock:
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True
    return ctx


def _read_whole(cfg: MagicMock) -> MagicMock:
    """Mark a mock config as read from whole files: a bare mock answers every flag as set."""
    cfg._base_unreadable = cfg._overlay_unreadable = cfg._config_layer_unread = False
    return cfg


class TestSpawnCwd:
    """``SubagentManager.spawn`` correctly validates and stores cwd."""

    @pytest.mark.asyncio
    async def test_spawn_without_cwd_leaves_field_empty(self) -> None:
        """Omitting cwd preserves backward-compatible behavior (empty string stored)."""
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = manager.spawn("t")
        assert info is not None
        assert info.cwd == ""

    @pytest.mark.asyncio
    async def test_spawn_with_valid_cwd_stores_resolved_path(
        self,
        tmp_path: Path,
    ) -> None:
        """Happy path: valid cwd is resolved and stored on SubagentInfo."""
        project = tmp_path / "project"
        project.mkdir()

        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        mock_cfg = _read_whole(MagicMock())
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path)]
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd=str(project))

        assert info is not None
        assert info.error == ""
        assert info.cwd == os.path.realpath(str(project))

    @pytest.mark.asyncio
    async def test_spawn_with_invalid_cwd_rejects_and_emits_sel(
        self,
        tmp_path: Path,
    ) -> None:
        """Invalid cwd returns a done SubagentInfo with error and emits rejected_invalid_cwd SEL.

        The rejection happens before a concurrency slot is consumed, so
        running_count is unchanged.
        """
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        running_before = manager._running_count
        mock_cfg = _read_whole(MagicMock())
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path / "allowed")]
        (tmp_path / "allowed").mkdir()

        sel_mock = MagicMock()
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel", return_value=sel_mock),
            patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd="/etc")

        assert info is not None
        assert info.done is True
        assert "spawn refused" in info.error
        assert manager._running_count == running_before
        # SEL audit trail fired with the right outcome
        calls = [
            c
            for c in sel_mock.log_tool_invocation.call_args_list
            if c.kwargs.get("outcome") == "rejected_invalid_cwd"
        ]
        assert len(calls) == 1
        assert "cwd" in calls[0].kwargs.get("metadata", {})

    @pytest.mark.asyncio
    async def test_spawn_cwd_disabled_when_allowlist_empty(
        self,
        tmp_path: Path,
    ) -> None:
        """Config with empty allowed_roots rejects any cwd (fails-closed)."""
        project = tmp_path / "project"
        project.mkdir()
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        mock_cfg = _read_whole(MagicMock())
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = []
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd=str(project))
        assert info is not None
        assert info.done is True
        assert "disabled" in info.error

    @pytest.mark.asyncio
    async def test_spawn_at_capacity_queues_cwd_for_dequeue(
        self,
        tmp_path: Path,
    ) -> None:
        """When pool is at capacity, the resolved cwd must survive the queue.

        Regression guard for the review-bot-flagged bug where the queue tuple
        only captured (task, parent, agent, max_turns) and cwd was silently
        dropped on dequeue, re-spawning the subagent in the default sandbox.
        """
        project = tmp_path / "project"
        project.mkdir()
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        # Force capacity: running_count already at max
        manager._running_count = manager._max_concurrent
        mock_cfg = _read_whole(MagicMock())
        mock_cfg.agent.spawn_min_memory_gb = 0
        mock_cfg.agent.subagent_cwd_allowed_roots = [str(tmp_path)]
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn("t", cwd=str(project))

        assert info is not None
        assert info.queued is True, "spawn at capacity should have been queued"
        # Queue must carry the resolved cwd so dequeue can re-spawn correctly.
        # The queue stores the full spawn() kwarg dict (not a 5-tuple) so a
        # drained spawn preserves approval_mode / silent / model / allowed_tools.
        assert len(manager._queue) == 1
        queued = manager._queue[0]
        assert queued["cwd"] == os.path.realpath(str(project))
        # ...and the pre-assigned id, so the drained agent runs under the id the
        # caller was handed.
        assert queued["_preassigned_id"] == info.id

    @pytest.mark.asyncio
    async def test_prevalidated_app_spawn_at_capacity_queues_without_its_prevalidation(
        self,
        tmp_path: Path,
    ) -> None:
        """A prevalidated app spawn queues at capacity but drops its prevalidation.

        ``_agent_prevalidated`` skips the drain-time agent scan, so a kept flag could run a
        same-named foreign agent under the app's auto-approval if the app's agent were
        removed meanwhile. The drain re-validates and re-proves ownership
        (``_validate_app_agent_ownership``); a failing row is refused and failed in the store.
        """
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        manager._running_count = manager._max_concurrent  # force capacity → queue path
        mock_cfg = _read_whole(MagicMock())
        mock_cfg.agent.spawn_min_memory_gb = 0
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent._vet_spawn_governance", return_value=None),
            patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=mock_cfg),
        ):
            info = manager.spawn(
                "t",
                agent="probe--probe-bg",
                app="probe",
                _agent_prevalidated=True,
            )

        assert info is not None
        assert info.queued is True and info.done is False
        entry = next(p for p in manager._queue if p["_preassigned_id"] == info.id)
        assert entry["_agent_prevalidated"] is False, "the drain must re-validate ownership"
        assert entry["app"] == "probe"

    @pytest.mark.asyncio
    async def test_spawn_fails_closed_when_config_load_raises(
        self,
        tmp_path: Path,
    ) -> None:
        """If KiroCrewConfig.load raises, reject cwd (fail-closed).

        Defaulting to the permissive ``["~/workspace"]`` would silently
        re-enable the feature for admins who explicitly disabled it with
        ``subagent_cwd_allowed_roots = []``.
        """
        project = tmp_path / "project"
        project.mkdir()
        manager = SubagentManager(
            sessions=_mock_sessions(),
            ctx_builder=_mock_ctx_builder_auto_spawn(),
        )
        await manager.wait_taskq_ready()
        load_mock = patch(
            "kiro_crew.subagent.KiroCrewConfig.load",
            side_effect=OSError("config unreadable"),
        )
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"), load_mock:
            info = manager.spawn("t", cwd=str(project))

        assert info is not None
        assert info.done is True
        assert "memory_unavailable: config unreadable" == info.error


# A config file that does not parse loads as defaults; the readers must not take those


def _roots_doc(roots: "list[str] | None") -> str:
    """A whole ``config.json`` holding *roots* (``None``: the key is missing)."""
    return json.dumps({} if roots is None else {"agent": {"subagent_cwd_allowed_roots": roots}})


#: The owner's empty list (overrides off), then a stray comma: the file does not parse.
_TORN = _roots_doc([])[:-1] + ",}"
_OWN = ["/srv/own-projects"]


def _write_config(base: str, local: "str | None" = None) -> KiroCrewConfig:
    """Write the two config files of the test's data home; the load of them."""
    config_path().write_text(base, encoding="utf-8")
    if local is not None:
        config_local_path().write_text(local, encoding="utf-8")
    return _reload()


def _reload() -> KiroCrewConfig:
    _invalidate_config_cache()
    load_memo.forget()
    return KiroCrewConfig.load()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A folder under a shipped root (``~/workspace``), with ``~`` at *tmp_path*."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    folder = tmp_path / "workspace" / "proj"
    folder.mkdir(parents=True)
    return str(folder)


@pytest.mark.parametrize(
    ("base", "local", "expected"),
    [
        (_roots_doc([]), None, []),
        (_roots_doc(None), None, DEFAULT_CWD_ALLOWED_ROOTS),
        (_roots_doc(_OWN), None, _OWN),
        (_TORN, None, []),
        (_roots_doc(None), _TORN, []),
        (_roots_doc(_OWN), _TORN, []),
    ],
    ids=["empty", "key-missing", "own", "base-torn", "overlay-torn", "own-and-overlay-torn"],
)
def test_whole_files_answer_as_written_and_a_torn_file_answers_no_roots(
    base: str, local: "str | None", expected: list
) -> None:
    assert backend_guards.allowed_cwd_roots(_write_config(base, local)) == expected


def test_a_missing_config_file_answers_the_shipped_roots_and_a_dangling_one_none(
    tmp_path: Path,
) -> None:
    """No file at all is not a tear; a file name whose target is gone is unknown, so off."""
    config_path().unlink(missing_ok=True)
    assert backend_guards.allowed_cwd_roots(_reload()) == DEFAULT_CWD_ALLOWED_ROOTS
    # A junction on Windows, which needs no privilege, so no host skips this.
    target = tmp_path / "gone"
    target.mkdir()
    make_dir_link(config_local_path(), target)
    target.rmdir()
    assert backend_guards.allowed_cwd_roots(_reload()) == []


async def _gate_refuses(cwd: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn())
    await manager.wait_taskq_ready()
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("t", cwd=cwd)
    assert info is not None
    return "cwd override is disabled" in info.error


async def _warm_refuses(cwd: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    warm = AsyncMock()
    monkeypatch.setattr("kiro_crew.spawn_warm.warm_project_agent_names", warm)
    await warm_project_agents_for_spawn(SimpleNamespace(), cwd)
    return warm.await_count == 0


async def _agent_check_refuses(cwd: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn())
    return await manager._check_agent_off_loop("reviewer", cwd) is None


async def _workflow_step_refuses(cwd: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    try:
        await vet_step_spawn(session_key="dashboard:made-up", agent="reviewer", cwd=cwd)
    except WorkflowSpawnRefused as refusal:
        return "cwd override is disabled" in str(refusal)
    return False


async def _worktree_refuses(cwd: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    handed: list[list[str]] = []

    def make(_cwd: str, _run_id: str, roots: list[str], **_kw: object) -> None:
        handed.append(list(roots))
        raise crewmate_worktree.WorktreeRefused("stopped by the test")

    monkeypatch.setattr(crewmate_worktree, "make_run_worktree", make)
    with pytest.raises(crewmate_worktree.WorktreeRefused):
        prepare_run_worktree("made-up-run", cwd)
    return handed == [[]]


async def _backend_guards_refuse(cwd: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    admitted: list[str] = []

    def folder(_manager: object, _parent: str, _agent: str, _execution: object, cwd: str) -> None:
        admitted.append(cwd)
        raise LookupError("stopped by the test")

    monkeypatch.setattr(backend_guards, "_admitted_agent_and_folder", folder)
    try:
        backend_guards.spawn_holds(SimpleNamespace(_sessions=MagicMock()), "", "", {"cwd": cwd})
    except LookupError:
        pass
    return not admitted


_READERS = [
    _gate_refuses,
    _warm_refuses,
    _agent_check_refuses,
    _workflow_step_refuses,
    _worktree_refuses,
    _backend_guards_refuse,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("refuses", _READERS, ids=lambda reader: reader.__name__.strip("_"))
@pytest.mark.parametrize(
    ("base", "local", "refused"),
    [(_roots_doc(None), None, False), (_TORN, None, True), (_roots_doc(None), _TORN, True)],
    ids=["whole", "base-torn", "overlay-torn"],
)
async def test_every_reader_refuses_a_shipped_root_while_a_config_file_does_not_parse(
    project: str, monkeypatch: pytest.MonkeyPatch, refuses, base: str, local, refused: bool
) -> None:
    """The issue's repro at each read site, with the parseable file as the control."""
    _write_config(base, local)
    assert await refuses(project, monkeypatch) is refused


@pytest.mark.asyncio
@pytest.mark.parametrize("boots_torn", [False, True], ids=["running", "booted-torn"])
@pytest.mark.parametrize("roots", [None, [], ["~/workspace"]], ids=["default", "empty", "own"])
async def test_a_gateway_refuses_through_a_tear_and_follows_the_file_once_it_parses(
    project: str, monkeypatch: pytest.MonkeyPatch, roots: "list[str] | None", boots_torn: bool
) -> None:
    """With a config watcher too: nothing kept through the tear lets a ``cwd`` in, and
    the owner's list is back with the repair (the gate reads through the config memo)."""
    whole, torn = _roots_doc(roots), _roots_doc(roots)[:-1] + ",}"
    steps = [(torn, True), (whole, roots == [])]
    for doc, refused in steps if boots_torn else [(whole, roots == []), *steps]:
        if live.snapshot() is None:
            live.watch().prime(_write_config(doc))
        else:
            _write_config(doc)
        await live.watch().refresh_now()
        assert await _gate_refuses(project, monkeypatch) is refused
