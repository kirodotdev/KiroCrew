"""A conversation's own working directory (``session_mounts``).

The rules a working directory is judged by, the registry the launch reads, the check
every spawn runs first, the pool and chat-sharing bypasses, an App's work folder, and
the two routes: ``POST /v1/conversations`` stores ``crew.workdir`` and every turn of
the conversation runs bound to it. A conversation without ``crew`` is checked to run
as before.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_crew_api_grant_turn import BOT, GRANT, ROSTER, _Turn
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse, by import

from kiro_crew import session_mounts
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.dashboard import crew_api_conversations, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_utils import session_key_for
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.local_authorization import KIND_INSTALLED, KIND_LOCAL, LocalCredential
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.session_mounts import SessionWorkspace, WorkspaceRefused
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def workspace_base(tmp_path, monkeypatch) -> Path:
    base = tmp_path.resolve() / "workspace"
    base.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(base))
    _install(APP)
    return base


def _install(app: str) -> Path:
    """*app*'s installed record, which a grant lookup reads before it makes a folder."""
    from kiro_crew.apps.manager_records import INSTALLED_META_FILENAME, app_dir

    record = app_dir(app) / INSTALLED_META_FILENAME
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{}", encoding="utf-8")
    return record


@pytest.fixture
def root(workspace_base) -> str:
    # Where an installed App's work folder is, under the test's workspace root.
    base = workspace_base / "apps" / "worker-app"
    for name in ("proj-a", "proj-b", "lib", "lib/inner"):
        (base / name).mkdir(parents=True)
    # As the gateway leaves a work folder it made (``workspace_roots``).
    (base / crew_api_conversations.WORK_FOLDER_MARK).write_text(
        crew_api_conversations._work_folder_mark("worker-app"), encoding="utf-8"
    )
    crew_api_conversations._remember_work_folder(str(base), "worker-app")
    return str(base)


def _refused(code: str, *args: Any) -> None:
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.check_workspace(*args)
    assert caught.value.code == code, caught.value.message


def _bound(key: str, workdir: str, root: str) -> SessionWorkspace:
    workspace = session_mounts.check_workspace(workdir, [root])
    session_mounts.bind(key, workspace)
    return workspace


# ── the rules ───────────────────────────────────────────────────────────────


def test_a_working_directory_sits_inside_a_root(root) -> None:
    a = os.path.join(root, "proj-a")
    workspace = session_mounts.check_workspace(a, [root])
    assert (workspace.roots, workspace.workdir) == ((root,), a)
    assert workspace.pinned == (os.lstat(a).st_dev, os.lstat(a).st_ino)
    assert session_mounts.served(workspace) == {"workdir": a}
    # A folder deeper in the root is a working directory too.
    inner = os.path.join(root, "lib", "inner")
    assert session_mounts.check_workspace(inner, [root]).workdir == inner


@pytest.mark.parametrize(
    "path, code",
    [
        ("relative/proj-a", "invalid_request"),
        ("{root}/proj-a/../proj-b", "invalid_request"),
        ("{root}/proj-a/", "invalid_request"),
        ("{root}{sep}missing", "mount_not_found"),
        ("{root}", "mount_outside_grant"),
        ("{outside}", "mount_outside_grant"),
    ],
)
def test_a_working_directory_is_taken_only_as_written(root, tmp_path, path, code) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    given = path.format(root=root, outside=outside.resolve(), sep=os.sep)
    _refused(code, given, [root])


def test_a_path_outside_the_grant_is_refused_before_it_is_read(root, tmp_path) -> None:
    # The same answer whether the folder exists or not: nothing outside the grant is read.
    for given in (str(tmp_path.resolve() / "absent"), str(tmp_path.resolve())):
        _refused("mount_outside_grant", given, [root])


def test_a_working_directory_that_is_a_file_is_not_found(root) -> None:
    Path(root, "notes.txt").write_text("x", encoding="utf-8")
    _refused("mount_not_found", os.path.join(root, "notes.txt"), [root])


def test_a_working_directory_through_a_link_is_refused(root, tmp_path) -> None:
    secret = tmp_path / "secret"
    secret.mkdir()
    make_dir_link(Path(root, "link"), secret)
    _refused("mount_is_link", os.path.join(root, "link"), [root])
    # A link above the working directory is a link too.
    make_dir_link(Path(root, "lib-link"), Path(root, "lib"))
    _refused("mount_is_link", os.path.join(root, "lib-link", "inner"), [root])


def test_a_root_through_a_link_gives_no_working_directory(root, tmp_path) -> None:
    make_dir_link(tmp_path / "root-link", Path(root))
    _refused("mount_is_link", os.path.join(root, "lib"), [str(tmp_path / "root-link")])


def test_a_path_this_host_cannot_name_is_a_bad_request(root) -> None:
    _refused("invalid_request", root + "/bad\ud800", [root])


@pytest.mark.parametrize("workdir", [None, 1, ["/x"], ""])
def test_a_working_directory_that_is_not_a_path_is_refused(root, workdir) -> None:
    _refused("invalid_request", workdir, [root])


def test_no_root_gives_no_working_directory(root) -> None:
    _refused("workspace_not_granted", os.path.join(root, "lib"), [])


def test_a_path_past_its_bound_is_refused(root) -> None:
    long = os.path.join(root, "x" * session_mounts.MAX_PATH_CHARS)
    _refused("invalid_request", long, [root])


def test_a_kept_workspace_reads_back_whole_or_not_at_all(root) -> None:
    workspace = session_mounts.check_workspace(os.path.join(root, "proj-a"), [root])
    kept = json.loads(json.dumps(session_mounts.to_record(workspace)))
    assert kept == {"roots": [root], "workdir": workspace.workdir}
    assert session_mounts.from_record(kept) == workspace
    for damaged in (
        {**kept, "tier": "strict"},
        {**kept, "mounts": []},
        {**kept, "roots": []},
        {**kept, "roots": ["relative"]},
        {**kept, "workdir": ""},
        {**kept, "workdir": "relative"},
        {"roots": [root]},
        [kept],
    ):
        with pytest.raises(ValueError):
            session_mounts.from_record(damaged)


def test_a_turn_rechecks_the_workspace_against_the_grant_now(root) -> None:
    a = os.path.join(root, "proj-a")
    kept = session_mounts.from_record(
        session_mounts.to_record(session_mounts.check_workspace(a, [root]))
    )
    assert kept.pinned is None
    admitted = session_mounts.recheck(kept, [root])
    assert admitted.pinned == (os.lstat(a).st_dev, os.lstat(a).st_ino)
    with pytest.raises(WorkspaceRefused) as gone:
        session_mounts.recheck(kept, [])
    assert gone.value.code == "workspace_not_granted"
    rename_with_retry(a, a + "-moved")
    make_dir_link(Path(a), Path(a + "-moved"))
    with pytest.raises(WorkspaceRefused) as swapped:
        session_mounts.recheck(kept, [root])
    assert swapped.value.code == "mount_is_link"


# ── engine settings ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "entry",
    [
        *session_mounts.ENGINE_CONFIG_ENTRIES,
        os.path.join(".kiro", "agents", "probe-bot.json"),
        os.path.join(".kiro", "settings", "mcp.json"),
    ],
)
def test_a_working_directory_with_engine_settings_is_refused(root, entry) -> None:
    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    # A turn writes an engine's own settings into its working directory.
    target = os.path.join(a, entry)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    Path(target).write_text("{}", encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.refuse_moved("k")
    assert caught.value.code == "mount_forbidden"
    _refused("mount_forbidden", a, [root])


def test_what_kiro_crew_and_kiro_cli_write_themselves_is_not_refused(root, monkeypatch) -> None:
    # kiro-cli makes .kiro/agents empty in its folder, and Kiro Crew writes its cli.json
    # overlay and lock before each spawn: neither picks the turn's agent or tools.
    a = os.path.join(root, "proj-a")
    os.makedirs(os.path.join(a, ".kiro", "agents"))
    os.makedirs(os.path.join(a, ".kiro", "settings"))
    Path(a, ".kiro", "settings", "cli.json").write_text("{}", encoding="utf-8")
    Path(a, ".kiro", "settings", ".kirocrew-cli-settings.lock").write_text("", "utf-8")
    session_mounts.check_workspace(a, [root])
    # Another turn's overlay write stages its temp file beside cli.json.
    for staged in (".aZ_09bcD.tmp", "tmpab12_xyz.tmp"):
        Path(a, ".kiro", "settings", staged).write_text("{}", encoding="utf-8")
        session_mounts.check_workspace(a, [root])
    # One renamed into cli.json between the listing and its lstat is not refused.
    real = os.listdir
    settings = os.path.join(a, ".kiro", "settings")
    with monkeypatch.context() as mp:
        mp.setattr(
            os, "listdir", lambda p: real(p) + [".gone_123.tmp"] if p == settings else real(p)
        )
        session_mounts.check_workspace(a, [root])
    Path(a, ".kiro", "settings", "mcp.json.tmp").write_text("{}", encoding="utf-8")
    _refused("mount_forbidden", a, [root])


def test_kiro_crews_own_claude_seed_is_not_refused(root, monkeypatch) -> None:
    a = os.path.join(root, "proj-a")
    os.makedirs(os.path.join(a, ".claude"))
    Path(a, ".claude", "settings.local.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.claude_project_settings_gate.local_seed_is_crews",
        lambda work_dir: str(work_dir) == a,
    )
    session_mounts.check_workspace(a, [root])


@pytest.mark.parametrize("entry", [".mcp.json", os.path.join(".codex", "config.toml")])
def test_engine_settings_above_the_working_directory_are_refused(root, entry) -> None:
    # Claude Code reads every .mcp.json from its folder up, codex every .codex layer:
    # the App's own folder above the working directory counts too.
    target = os.path.join(root, entry)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    Path(target).write_text("{}", encoding="utf-8")
    _refused("mount_forbidden", os.path.join(root, "proj-a"), [root])


def test_instruction_files_in_the_working_directory_are_only_files(root) -> None:
    a = os.path.join(root, "proj-a")
    for name in ("CLAUDE.md", "AGENTS.md", os.path.join(".kiro", "steering", "s.md")):
        os.makedirs(os.path.dirname(os.path.join(a, name)), exist_ok=True)
        Path(a, name).write_text("text", encoding="utf-8")
    os.makedirs(os.path.join(a, ".claude", "commands"))
    session_mounts.check_workspace(a, [root])


@pytest.mark.parametrize("name", [".kiro", ".claude"])
def test_a_linked_settings_folder_in_the_working_directory_is_refused(root, tmp_path, name):
    a = os.path.join(root, "proj-a")
    outside = tmp_path / "outside-settings"
    outside.mkdir()
    make_dir_link(Path(a, name), outside)
    _refused("mount_forbidden", a, [root])


# ── the registry and the launch ───────────────────────────────────────────────


def test_a_session_is_bound_once_and_unbound(root) -> None:
    workspace = session_mounts.check_workspace(os.path.join(root, "proj-a"), [root])
    session_mounts.bind("dashboard:resp-g-1", workspace)
    assert session_mounts.workspace_of("dashboard:resp-g-1") == workspace
    assert session_mounts.confined("dashboard:resp-g-1")
    assert not session_mounts.confined("dashboard:other")
    assert session_mounts.workspace_of(None) is None
    with pytest.raises(ValueError):
        session_mounts.bind("dashboard:resp-g-1", workspace)
    with pytest.raises(ValueError):
        session_mounts.bind("", workspace)
    session_mounts.unbind("dashboard:resp-g-1")
    assert not session_mounts.confined("dashboard:resp-g-1")


def test_a_bound_session_takes_no_pooled_and_no_shared_process(root) -> None:
    from kiro_crew.acp.chat_runtime_sharing import chat_sharing_ineligible_reason
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
    from kiro_crew.session_allocation_parts.cold_start_reads import _session_masks_need_cold_start

    def reason() -> str:
        return chat_sharing_ineligible_reason(
            session_key="dashboard:resp-g-2",
            memory_mode="persistent",
            sharing_enabled=True,
            backend=ACP_BACKEND_CODEX,
            member_context=False,
            harness_enabled=True,
        )

    assert reason() != "session_workspace"
    _bound("dashboard:resp-g-2", os.path.join(root, "proj-a"), root)
    assert _session_masks_need_cold_start("dashboard:resp-g-2") is True
    assert reason() == "session_workspace"


def test_the_spawn_check_refuses_a_moved_or_never_pinned_working_directory(root) -> None:
    a = os.path.join(root, "proj-a")
    session_mounts.refuse_moved("unbound")
    _bound("k", a, root)
    session_mounts.refuse_moved("k")
    # A kept workspace that no turn admitted has nothing to compare with.
    session_mounts.bind("never", SessionWorkspace(roots=(root,), workdir=a))
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.refuse_moved("never")
    assert caught.value.code == "mount_not_found"
    # Another real directory takes the name after the turn was admitted.
    rename_with_retry(a, a + "-old")
    os.mkdir(a)
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.refuse_moved("k")
    assert caught.value.code == "mount_not_found"


def test_the_gateway_writes_no_git_exclude_outside_a_conversations_folder(
    root, tmp_path, monkeypatch
) -> None:
    from kiro_crew import workspace_cli_settings

    a = os.path.join(root, "proj-a")
    # A linked worktree whose common git dir is outside the working directory.
    common = tmp_path / "elsewhere.git"
    (common / "objects").mkdir(parents=True)
    (common / "info").mkdir()
    (common / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    monkeypatch.setattr(workspace_cli_settings, "_git_common_dir", lambda work_dir: common)
    _bound("k", a, root)
    workspace_cli_settings._exclude_from_git(Path(a))
    assert not (common / "info" / "exclude").exists()
    # A session that is not bound keeps its exclude lines.
    session_mounts.unbind("k")
    workspace_cli_settings._exclude_from_git(Path(a))
    assert (common / "info" / "exclude").exists()


def test_the_cli_settings_overlay_is_never_written_outside_a_conversation(root, tmp_path):
    from kiro_crew import workspace_cli_settings

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    # A turn links .kiro out of its folder after the turn was admitted.
    outside = tmp_path / "outside-kiro"
    outside.mkdir()
    make_dir_link(Path(a, ".kiro"), outside)
    with pytest.raises(OSError):
        with workspace_cli_settings.workspace_cli_settings_lock(Path(a)):
            pass
    assert os.listdir(outside) == []


def test_a_working_directory_replaced_by_a_link_keeps_the_gateway_inside(root, tmp_path):
    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    outside = tmp_path / "outside-proj"
    outside.mkdir()
    rename_with_retry(a, a + "-moved")
    make_dir_link(Path(a), outside)
    assert not session_mounts.gateway_may_write(a, os.path.join(a, ".kiro", "settings"))


def test_a_working_directory_replaced_by_another_folder_is_not_written(root):
    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    target = os.path.join(a, ".kiro", "settings")
    assert session_mounts.gateway_may_write(a, target)
    # Outside the working directory, the gateway writes nothing for it.
    assert not session_mounts.gateway_may_write(a, os.path.join(root, "proj-b"))
    # Another session's working directory is not limited by this binding.
    assert session_mounts.gateway_may_write(os.path.join(root, "proj-b"), root)
    # Another checkout put at the same path after the turn was admitted.
    rename_with_retry(a, a + "-moved")
    os.mkdir(a)
    assert not session_mounts.gateway_may_write(a, target)


def _seeding_runtime(work_dir: str) -> SimpleNamespace:
    """A runtime double whose spawn plan writes a Claude seed in its working directory,
    as ``ClaudeLaunch.resolve_spawn`` does, then stops."""

    async def _source_agent(agent: str) -> str:
        return agent

    async def _resolve_spawn_plan() -> None:
        os.makedirs(os.path.join(work_dir, ".claude"), exist_ok=True)
        Path(work_dir, ".claude", "settings.local.json").write_text("{}", encoding="utf-8")
        raise LookupError("plan stops here")

    return SimpleNamespace(
        _process=None,
        _agent="a",
        _source_agent=_source_agent,
        _harness=SimpleNamespace(
            reclaim_policy=lambda **kw: SimpleNamespace(max_age_secs=0, max_rss_mb=0)
        ),
        _max_age_secs=0,
        _max_rss_mb=0,
        _work_dir=work_dir,
        _launch_agent=None,
        _governance_scope=("k",),
        _resolve_spawn_plan=_resolve_spawn_plan,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["replaced", "removed"])
async def test_a_working_directory_changed_after_admission_is_refused_before_any_write(
    root, change
) -> None:
    from kiro_crew.acp import client_spawn_env, client_start, runtime_spawn_launch
    from kiro_crew.acp.launch import SessionMaskRefused

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    rename_with_retry(a, a + "-moved")
    if change == "replaced":
        os.mkdir(a)
    with pytest.raises(SessionMaskRefused):
        await runtime_spawn_launch._spawn_admitted(_seeding_runtime(a))
    client = SimpleNamespace(_work_dir=a, _session_key="k", _agent="a")
    # The client's first ensure_ready makes the work dir before any spawn.
    with pytest.raises(SessionMaskRefused):
        client_start._make_work_dir(client)
    with pytest.raises(SessionMaskRefused):
        client_spawn_env._prepare_spawn_workspace(client)
    if change == "replaced":
        assert os.listdir(a) == []
    else:
        # A removed working directory is not made again.
        assert not os.path.lexists(a)


@pytest.mark.parametrize("bound_key", ["k", None])
def test_the_process_handoff_checks_the_working_directory_again(
    root, tmp_path, monkeypatch, bound_key
) -> None:
    from test_acp_launch_goldens import (
        _FakeHost,
        _launch_env,
        _launch_tools,
        _Recording,
        _request,
        _run_launch,
        _Scratch,
    )

    from kiro_crew.acp.launch import SessionMaskRefused

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    # Replaced after the driver's own check, while the launch prepared the process.
    rename_with_retry(a, a + "-moved")
    os.mkdir(a)
    _launch_env(monkeypatch)
    rec = _Recording()
    tools = _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch"))
    request = _request(workspace_session=bound_key)
    if bound_key is None:
        _run_launch(_FakeHost(Path(a)), request, tools)  # a session with no workspace
        assert "create_subprocess_limited" in rec.calls
        return
    with pytest.raises(SessionMaskRefused):
        _run_launch(_FakeHost(Path(a)), request, tools)
    assert "create_subprocess_limited" not in rec.calls


def test_a_spawn_retry_checks_the_working_directory_again(root, tmp_path, monkeypatch) -> None:
    import dataclasses

    from test_acp_launch_goldens import (
        _FakeHost,
        _launch_env,
        _launch_tools,
        _Recording,
        _request,
        _run_launch,
        _Scratch,
    )

    from kiro_crew.acp import runtime as runtime_mod
    from kiro_crew.acp.launch import SessionMaskRefused

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    monkeypatch.setattr(runtime_mod, "_ACP_RUNTIME_RESPAWN_BACKOFF_S", 0)
    _launch_env(monkeypatch)
    attempts: list[str] = []

    async def _create(*argv, **kwargs):
        attempts.append(kwargs["cwd"])
        # The first creation fails, and the folder is replaced during the backoff.
        rename_with_retry(a, a + "-moved")
        os.mkdir(a)
        raise OSError("text file busy")

    tools = dataclasses.replace(
        _launch_tools(
            _Recording(),
            scratch=_Scratch(tmp_path / "scratch"),
            retrying=runtime_mod._retrying_spawn_factory,
        ),
        create_subprocess_limited=_create,
    )
    with pytest.raises(SessionMaskRefused):
        _run_launch(_FakeHost(Path(a)), _request(workspace_session="k"), tools)
    assert len(attempts) == 1


@pytest.mark.parametrize("bound_key", ["k", None])
def test_a_bound_session_never_starts_in_another_folder(
    root, tmp_path, monkeypatch, bound_key
) -> None:
    from test_acp_launch_goldens import (
        _FakeHost,
        _launch_env,
        _launch_tools,
        _Recording,
        _request,
        _run_launch,
        _Scratch,
    )

    from kiro_crew.acp.launch import SessionMaskRefused

    a = os.path.join(root, "proj-a")
    b = os.path.join(root, "proj-b")
    _bound("k", a, root)
    _launch_env(monkeypatch)
    rec = _Recording()
    tools = _launch_tools(rec, scratch=_Scratch(tmp_path / "scratch"))
    request = _request(workspace_session=bound_key)
    # The host would run in folder B (as a Bot's own directory would), not in A.
    if bound_key is None:
        _run_launch(_FakeHost(Path(b)), request, tools)  # a session with no workspace
        assert "create_subprocess_limited" in rec.calls
        return
    with pytest.raises(SessionMaskRefused):
        _run_launch(_FakeHost(Path(b)), request, tools)
    assert "create_subprocess_limited" not in rec.calls
    # The bound folder itself still starts.
    _run_launch(_FakeHost(Path(a)), request, tools)
    assert "create_subprocess_limited" in rec.calls


@pytest.mark.asyncio
async def test_a_fresh_conversation_on_a_moved_working_directory_writes_no_seed(
    root, tmp_path, monkeypatch
) -> None:
    from test_acp_client_new_conversation import _live_claude

    from kiro_crew.acp.launch import SessionMaskRefused

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)
    rename_with_retry(a, a + "-moved")
    os.mkdir(a)
    steps: list[str] = []
    client = _live_claude(tmp_path, monkeypatch, steps)
    client._session_key = "k"
    with pytest.raises(SessionMaskRefused):
        await client.new_conversation()
    # The process is ended, so the next turn's spawn meets the same check.
    assert steps == ["kill"]


@pytest.mark.asyncio
async def test_the_session_cwd_is_checked_again_after_the_spawn(root) -> None:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.launch import SessionMaskRefused
    from kiro_crew.acp.runtime import AcpRuntime

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)

    def _client(key: str | None) -> SimpleNamespace:
        return SimpleNamespace(_session_key=key, _bound_workspace_fd=None, _spawn_work_dir=a)

    def _runtime(key: str) -> SimpleNamespace:
        return SimpleNamespace(_governance_scope=(key,), _bound_workspace_fd=None, _work_dir=a)

    # The spawn's check passed; the folder is still the admitted one.
    assert await AcpClient._session_work_dir(_client("k")) == a
    assert await AcpRuntime._session_work_dir(_runtime("k")) == a
    # Another folder put at the name during ``initialize``, before session/new or load.
    rename_with_retry(a, a + "-moved")
    os.mkdir(a)
    with pytest.raises(SessionMaskRefused):
        await AcpClient._session_work_dir(_client("k"))
    with pytest.raises(SessionMaskRefused):
        await AcpRuntime._session_work_dir(_runtime("k"))
    # A session with no workspace is left as it is.
    assert await AcpClient._session_work_dir(_client(None)) == a
    assert await AcpRuntime._session_work_dir(_runtime("other")) == a


class _ReachedTheWrite(Exception):
    """Raised by a stub's write lock: the frame got past every check."""


@pytest.mark.asyncio
async def test_a_session_open_frame_checks_the_working_directory_as_it_is_written(root) -> None:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.launch import SessionMaskRefused
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import (
        METHOD_PROMPT,
        METHOD_SESSION_LOAD,
        METHOD_SESSION_NEW,
        METHOD_SESSION_RESUME,
    )

    a = os.path.join(root, "proj-a")
    _bound("k", a, root)

    def _lock() -> None:
        raise _ReachedTheWrite

    def _stub(**key: Any) -> SimpleNamespace:
        return SimpleNamespace(
            _process=SimpleNamespace(stdin=MagicMock()),
            _stdin_write_lock=_lock,
            _bound_workspace_fd=None,
            _spawn_work_dir=a,
            _work_dir=a,
            **key,
        )

    client, runtime = _stub(_session_key="k"), _stub(_governance_scope=("k",))
    # The runtime's own request path, as session/new takes it after a start-permit wait.
    runtime.__dict__.update(
        _dead=False,
        _native_skill_projection=None,
        _launch_agent="",
        _agent="",
        _next_id=1,
        _session_queues={"s": object()},
        _routed_requests={},
    )
    runtime._write_request_bounded = lambda *args, **kw: AcpRuntime._write_request_bounded(
        runtime, *args, **kw
    )
    # The cwd was read while the folder was still the admitted one; a permit wait or
    # a retry then lets another folder be put at the name.
    assert await AcpClient._session_work_dir(client) == a
    assert await AcpRuntime._session_work_dir(runtime) == a
    rename_with_retry(a, a + "-moved")
    os.mkdir(a)
    pairs = (
        (AcpClient._write_request_bounded, client),
        (AcpRuntime._write_request_bounded, runtime),
    )
    for write, host in pairs:
        for method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD, METHOD_SESSION_RESUME):
            with pytest.raises(SessionMaskRefused):
                await write(host, b"{}", 1, method)
        # Any other frame goes on to the write.
        with pytest.raises(_ReachedTheWrite):
            await write(host, b"{}", 1, METHOD_PROMPT)
    with pytest.raises(SessionMaskRefused):
        await AcpRuntime.send_request(runtime, METHOD_SESSION_NEW, {"sessionId": "s", "cwd": a})
    assert runtime._routed_requests == {}
    for _, host in pairs:
        host._process.stdin.write.assert_not_called()
    # A session with no workspace is written as before.
    for write, host in (
        (AcpClient._write_request_bounded, _stub(_session_key=None)),
        (AcpRuntime._write_request_bounded, _stub(_governance_scope=("other",))),
    ):
        with pytest.raises(_ReachedTheWrite):
            await write(host, b"{}", 1, METHOD_SESSION_NEW)


# ── the routes ────────────────────────────────────────────────────────────────

APP = "worker-app"


def _credential(kind: str) -> LocalCredential:
    return LocalCredential(
        client_id=APP,
        grant_id=GRANT,
        scopes=frozenset({"responses:write", "bots:chat", "conversations:read"}),
        namespace="default",
        kind=kind,
        app=APP if kind == KIND_INSTALLED else "",
    )


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: an installed App's grant, a local grant, or the owner."""
    kind = request.headers.get("X-Test-Kind")
    if kind is None:
        request["user"] = "owner"
        request["app"] = ""
        return await handler(request)
    request["user"] = f"app:{GRANT}"
    request["app"] = f"local-grant:{GRANT}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = _credential(kind)
    return await handler(request)


# The bearer is what the fake grant store reads the credential from again.
INSTALLED = {"X-Test-Kind": KIND_INSTALLED, "Authorization": f"Bearer {KIND_INSTALLED}"}
LOCAL = {"X-Test-Kind": KIND_LOCAL, "Authorization": f"Bearer {KIND_LOCAL}"}


class _Recording(_Turn):
    """A turn that also reads, while it runs, what its session is bound to."""

    def __init__(self) -> None:
        super().__init__()
        self.bound: list[SessionWorkspace | None] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        self.bound.append(session_mounts.workspace_of(session_key_for(slot.key, "")))
        self.project = slot.project
        await super().__call__(state, slot, message, **kwargs)


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch, root):
    audit = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr(responses, "sel", lambda: audit)
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    names = ["bots_a_turn_may_run", "memory_setting", "holds_scope", "workspace_roots"]
    names += ["verify", "_working_grant"]
    grants = Mock(spec=names)
    grants.holds_scope.return_value = True
    grants.verify.side_effect = lambda token, **_expired_ok: _credential(token)
    grants._working_grant.return_value = {"kind": KIND_INSTALLED}
    grants.bots_a_turn_may_run.side_effect = lambda grant_id, now_is: [BOT]
    # A local grant the owner gave no work folder.
    grants.workspace_roots.return_value = ()
    grants.memory_setting.return_value = "read"
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = "owner"

    async def _models() -> list[dict[str, Any]]:
        return [{"id": BOT}]

    async def _signed_in(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(responses, "usable_models_off_loop", _models)
    monkeypatch.setattr(responses, "rerun_signs_in_via_kiro_cli", _signed_in)
    turn = _Recording()
    monkeypatch.setattr(responses, "_run_chat", turn)
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    async with TestClient(TestServer(app)) as test_client:
        test_client.turn = turn
        yield test_client


async def _make(client, crew: Any, headers: dict[str, str] = INSTALLED):
    response = await client.post("/v1/conversations", json={"crew": crew}, headers=headers)
    return response.status, await response.json()


async def _turn(client, conversation_id: str):
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": conversation_id},
        headers=INSTALLED,
    )
    return response.status, await response.json()


@pytest.mark.asyncio
async def test_an_app_runs_every_turn_of_its_conversation_in_its_working_directory(
    client, root
) -> None:
    a = os.path.join(root, "proj-a")
    status, made = await _make(client, {"workdir": a})
    assert status == 200, made
    assert made["crew"]["workdir"] == a
    assert "sandbox" not in made["crew"] and "mounts" not in made["crew"]
    read = await client.get(f"/v1/conversations/{made['id']}", headers=INSTALLED)
    assert (await read.json())["crew"]["workdir"] == a

    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "patch it", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 200, await response.json()
    bound = client.turn.bound[-1]
    assert bound is not None and bound.workdir == a and bound.roots == (root,)
    # Pinned by the turn itself, not taken from the record.
    assert bound.pinned == (os.lstat(a).st_dev, os.lstat(a).st_ino)
    assert client.turn.project == a
    # Unbound once the turn is over and its session closed.
    await async_wait_until(lambda: session_mounts._BOUND == {})


@pytest.mark.asyncio
async def test_a_conversation_without_crew_runs_as_before(client) -> None:
    response = await client.post("/v1/conversations", json={}, headers=INSTALLED)
    made = await response.json()
    assert response.status == 200 and "workdir" not in made["crew"]
    record = client.app[CONVERSATIONS_KEY].load(made["id"], Caller(GRANT))
    assert crew_api_conversations.WORKSPACE_FIELD not in record
    status, _body = await _turn(client, made["id"])
    assert status == 200
    assert client.turn.bound == [None]
    assert not client.turn.project


@pytest.mark.asyncio
async def test_a_working_directory_needs_a_grant_that_gives_folders(client, root) -> None:
    status, body = await _make(client, {"workdir": os.path.join(root, "proj-a")}, LOCAL)
    assert (status, body["error"]["code"]) == (403, "workspace_not_granted")


@pytest.mark.asyncio
async def test_the_machine_owner_works_inside_the_workspace_root(client, root) -> None:
    status, body = await _make(client, {"workdir": os.path.join(root, "proj-a")}, {})
    assert status == 200, body
    assert body["crew"]["workdir"] == os.path.join(root, "proj-a")
    status, body = await _make(client, {"workdir": os.path.abspath(os.sep + "etc")}, {})
    assert (status, body["error"]["code"]) == (403, "mount_outside_grant")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "crew, status, code",
    [
        ({"sandbox": "strict"}, 400, "invalid_request"),
        ({"mounts": [{"path": "/x"}]}, 400, "invalid_request"),
        ({"workdir": "/x", "sandbox": "strict"}, 400, "invalid_request"),
        ({"workdir": "/x", "network": "off"}, 400, "invalid_request"),
        ({"workdir": None}, 400, "invalid_request"),
        ({"workdir": 1}, 400, "invalid_request"),
        (None, 400, "invalid_request"),
        ({}, 400, "invalid_request"),
        ("x", 400, "invalid_request"),
        ({"workdir": "relative"}, 400, "invalid_request"),
        # Absolute and written as this host writes paths, so only the grant refuses it.
        ({"workdir": os.path.abspath(os.sep + "etc")}, 403, "mount_outside_grant"),
    ],
)
async def test_a_wrong_crew_makes_nothing(client, crew, status, code) -> None:
    got, body = await _make(client, crew)
    assert (got, body["error"]["code"]) == (status, code)
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_a_missing_or_linked_working_directory_makes_nothing(client, root) -> None:
    got, body = await _make(client, {"workdir": os.path.join(root, "missing")})
    assert (got, body["error"]["code"]) == (400, "mount_not_found")
    make_dir_link(Path(root, "link"), Path(root, "proj-a"))
    got, body = await _make(client, {"workdir": os.path.join(root, "link")})
    assert (got, body["error"]["code"]) == (400, "mount_is_link")
    Path(root, "proj-b", ".mcp.json").write_text("{}", encoding="utf-8")
    got, body = await _make(client, {"workdir": os.path.join(root, "proj-b")})
    assert (got, body["error"]["code"]) == (403, "mount_forbidden")
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_a_request_over_the_conversation_limit_makes_no_work_folder(
    client, root, monkeypatch
) -> None:
    looked: list[Any] = []
    monkeypatch.setattr(crew_api_conversations, "GRANT_EMPTY_CONVERSATIONS_MAX", 0)
    monkeypatch.setattr(crew_api_conversations, "workspace_roots", looked.append)
    status, body = await _make(client, {"workdir": os.path.join(root, "proj-a")})
    assert (status, body["error"]["code"]) == (403, "conversation_limit_reached")
    assert looked == []  # counted before any folder is made or read


@pytest.mark.asyncio
async def test_a_retry_answers_as_the_first_request_whatever_the_folder_is_now(
    client, root
) -> None:
    a = os.path.join(root, "proj-a")
    body = {"crew": {"workdir": a}}
    headers = {**INSTALLED, "Idempotency-Key": "make-proj-a"}
    first = await client.post("/v1/conversations", json=body, headers=headers)
    made = await first.json()
    assert first.status == 200, made
    os.rmdir(a)
    again = await client.post("/v1/conversations", json=body, headers=headers)
    assert (again.status, (await again.json())["id"]) == (200, made["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("crew", [{"workdir": "/x"}, None])
async def test_a_turn_never_takes_crew_itself(client, root, crew) -> None:
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "crew": crew},
        headers=INSTALLED,
    )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "unsupported_parameter"


@pytest.mark.asyncio
async def test_a_turn_is_refused_when_its_folder_changed(client, root, monkeypatch) -> None:
    a = os.path.join(root, "proj-a")
    _status, made = await _make(client, {"workdir": a})
    store = client.app[CONVERSATIONS_KEY]
    renewed = Mock(wraps=store.turn_started)
    monkeypatch.setattr(store, "turn_started", renewed)
    rename_with_retry(a, a + "-moved")
    make_dir_link(Path(a), Path(a + "-moved"))
    status, body = await _turn(client, made["id"])
    assert (status, body["error"]["code"]) == (409, "mount_is_link")
    assert client.turn.bound == []
    # A refused turn renews nothing: the continuation never started.
    assert renewed.call_count == 0


@pytest.mark.asyncio
async def test_a_turn_is_refused_when_the_grant_no_longer_gives_the_folder(
    client, root, monkeypatch
) -> None:
    _status, made = await _make(client, {"workdir": os.path.join(root, "proj-a")})
    monkeypatch.setattr(responses, "workspace_roots", lambda credential: ())
    status, body = await _turn(client, made["id"])
    assert (status, body["error"]["code"]) == (403, "workspace_not_granted")
    assert client.turn.bound == []


@pytest.mark.asyncio
async def test_a_turn_whose_folder_now_holds_engine_settings_is_forbidden(client, root) -> None:
    a = os.path.join(root, "proj-a")
    _status, made = await _make(client, {"workdir": a})
    Path(a, ".mcp.json").write_text("{}", encoding="utf-8")
    status, body = await _turn(client, made["id"])
    assert (status, body["error"]["code"]) == (403, "mount_forbidden")
    assert client.turn.bound == []


@pytest.mark.asyncio
async def test_a_workspace_stays_bound_until_its_session_is_closed(root) -> None:
    closed: list[str] = []
    gate = asyncio.Event()

    async def destroy(key: str) -> None:
        await gate.wait()
        closed.append(key)

    state = SimpleNamespace(sessions=SimpleNamespace(destroy=destroy))
    _bound("k", os.path.join(root, "proj-a"), root)
    release = asyncio.ensure_future(responses._release_workspace(state, "k", None))
    await asyncio.sleep(0)
    assert session_mounts.confined("k")
    gate.set()
    await release
    assert closed == ["k"] and not session_mounts.confined("k")


@pytest.mark.asyncio
async def test_a_session_that_cannot_be_closed_stays_bound(root) -> None:
    async def destroy(key: str) -> None:
        raise RuntimeError("busy")

    _bound("k", os.path.join(root, "proj-a"), root)
    await responses._release_workspace(
        SimpleNamespace(sessions=SimpleNamespace(destroy=destroy)), "k", None
    )
    assert session_mounts.confined("k")


def test_a_record_with_a_damaged_workspace_is_set_aside(tmp_path, root) -> None:
    store = crew_api_conversations.ConversationStore(directory=tmp_path / "records")
    workspace = session_mounts.check_workspace(os.path.join(root, "proj-a"), [root])
    made = store.create({}, Caller(GRANT), workspace=workspace)
    assert store.load(made["id"], Caller(GRANT)) is not None
    path = store._path(made["id"])
    raw = json.loads(path.read_text())
    raw[crew_api_conversations.WORKSPACE_FIELD]["tier"] = "strict"
    path.write_text(json.dumps(raw))
    assert store.load(made["id"], Caller(GRANT)) is None


# ── an App's work folder ──────────────────────────────────────────────────────


def test_an_installed_apps_grant_gives_its_own_work_folder(workspace_base, tmp_path) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    folder = str(workspace_base / "apps" / APP)
    assert crew_api_conversations.workspace_roots(installed) == (folder,)
    assert os.path.isdir(folder)
    # Outside the data home, where a Bot's project may live.
    assert not folder.startswith(str(tmp_path.resolve() / ".kiro"))
    assert crew_api_conversations.workspace_roots(None) == (str(workspace_base),)


def test_a_volume_that_ignores_case_gives_the_work_folder_its_spelling_on_disk(
    workspace_base, monkeypatch
) -> None:
    # As on Windows with an ``Apps`` folder already there: ``apps`` names it too, and
    # ``realpath`` answers with the spelling on disk.
    made, on_disk = str(workspace_base / "apps"), str(workspace_base / "Apps")
    (workspace_base / "Apps" / APP).mkdir(parents=True)
    realpath = os.path.realpath

    def case_insensitive_realpath(path: Any, **kwargs: Any) -> str:
        real = realpath(path, **kwargs)
        return on_disk + real[len(made) :] if (real + os.sep).startswith(made + os.sep) else real

    monkeypatch.setattr(os.path, "realpath", case_insensitive_realpath)
    monkeypatch.setattr(os.path, "normcase", str.lower)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert folder == os.path.join(on_disk, APP)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]
    assert session_mounts.checked_roots([folder]) == (folder,)
    (Path(folder) / "proj").mkdir()
    workdir = os.path.join(folder, "proj")
    assert session_mounts.check_workspace(workdir, [folder]).workdir == workdir


def test_the_record_is_on_disk_before_the_work_folder_is_marked(workspace_base, monkeypatch):
    folder = workspace_base / "apps" / APP
    mark = folder / crew_api_conversations.WORK_FOLDER_MARK
    record_dir = os.path.dirname(crew_api_conversations._work_folder_record(APP))
    synced: list[tuple[str, bool]] = []
    real = crew_api_conversations.fsync_dir

    def recording(path: Any, **kwargs: Any) -> None:
        synced.append((os.fspath(path), os.path.lexists(mark)))
        real(path, **kwargs)

    monkeypatch.setattr(crew_api_conversations, "fsync_dir", recording)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    assert crew_api_conversations.workspace_roots(installed) == (str(folder),)
    # Each folder made for the record is synced into its parent too.
    assert (record_dir, False) in synced and (os.path.dirname(record_dir), False) in synced
    # A first use cut off after its row was written, before the mark: the row it
    # finds is synced again before the mark goes in.
    os.unlink(mark)
    synced.clear()
    assert crew_api_conversations.workspace_roots(installed) == (str(folder),)
    assert (record_dir, False) in synced and mark.exists()


def test_a_folder_the_gateway_did_not_make_is_no_apps_work_folder(workspace_base) -> None:
    (workspace_base / "apps" / APP).mkdir(parents=True)
    (workspace_base / "apps" / APP / "owner-notes").write_text("x", encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


def test_a_first_use_cut_off_before_its_mark_is_finished_on_the_next(workspace_base) -> None:
    folder = workspace_base / "apps" / APP
    folder.mkdir(parents=True)
    # A first use stopped after making the folder, or mid-way through the mark.
    left = crew_api_conversations.WORK_FOLDER_MARK + ".new.cut-off"
    (folder / left).write_text("fac", "utf-8")
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    assert crew_api_conversations.workspace_roots(installed) == (str(folder),)
    assert sorted(os.listdir(folder)) == [crew_api_conversations.WORK_FOLDER_MARK, left]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_pipe_at_the_marks_name_is_refused_without_waiting(workspace_base) -> None:
    folder = workspace_base / "apps" / APP
    folder.mkdir(parents=True)
    os.mkfifo(folder / crew_api_conversations.WORK_FOLDER_MARK)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


def test_first_uses_at_once_all_get_the_work_folder(workspace_base) -> None:
    import concurrent.futures

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: crew_api_conversations.workspace_roots(installed), range(8)))
    assert got == [(str(workspace_base / "apps" / APP),)] * 8


def test_another_gateways_work_folder_is_not_this_ones(
    workspace_base, monkeypatch, tmp_path
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    crew_api_conversations.workspace_roots(installed)
    # A second gateway of the same account, with its own data home, the same App name.
    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path / "other-home")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"


def _left_record(app: str) -> str:
    record = crew_api_conversations._work_folder_record(app)
    (left,) = [n for n in os.listdir(os.path.dirname(record)) if n.startswith(APP + ".left-")]
    return os.path.join(os.path.dirname(record), left)


def test_an_uninstall_keeps_the_work_folder_and_names_it(workspace_base) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    Path(folder, "notes.txt").write_text("x", encoding="utf-8")
    assert crew_api_conversations.leave_work_folders(APP) == ([folder], None)
    # Nothing is deleted.
    assert sorted(os.listdir(folder)) == [crew_api_conversations.WORK_FOLDER_MARK, "notes.txt"]
    # The record is set aside: it still lists the folder, and grants it no more.
    assert not os.path.exists(crew_api_conversations._work_folder_record(APP))
    assert folder in Path(_left_record(APP)).read_text(encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    # Once the owner deletes it, a later App under the name gets an empty one.
    import shutil

    shutil.rmtree(folder)
    assert crew_api_conversations.workspace_roots(installed) == (folder,)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]


def test_an_uninstall_names_a_work_folder_made_under_the_default_root(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.config import loader, loader_locations

    # The saved workspace root is blocked by a file, so the folder is made under the
    # default root; the uninstall must name it there too.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    saved = tmp_path / "workspace_dir"
    saved.write_text(str(blocker / "ws"), encoding="utf-8")
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    monkeypatch.setattr(loader_locations, "_workspace_dir_file", lambda: saved)
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: tmp_path / "default")
    _install(APP)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert folder.startswith(str((tmp_path / "default").resolve()))
    assert crew_api_conversations.leave_work_folders(APP) == ([folder], None)
    assert os.path.isdir(folder)


def test_an_uninstall_names_a_work_folder_under_an_earlier_workspace_root(
    workspace_base, tmp_path, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (old,) = crew_api_conversations.workspace_roots(installed)
    # The owner moves the workspace root, then uninstalls the App with its data.
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    assert crew_api_conversations.leave_work_folders(APP) == ([old], None)
    assert os.path.isdir(old)


def test_an_uninstall_names_a_work_folder_whose_volume_is_not_mounted(
    workspace_base, tmp_path
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # The volume that holds the workspace is gone at the uninstall.
    away = tmp_path / "away"
    rename_with_retry(str(workspace_base), str(away))
    assert crew_api_conversations.leave_work_folders(APP) == ([folder], None)
    assert folder in Path(_left_record(APP)).read_text(encoding="utf-8")


def test_an_uninstall_lists_every_recorded_path_whatever_it_holds_now(workspace_base) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # The owner moves the work folder aside and puts another project at its path.
    rename_with_retry(folder, folder + "-aside")
    os.mkdir(folder)
    Path(folder, "unrelated.txt").write_text("x", encoding="utf-8")
    # The path is listed for the owner to look at; nothing there is judged or touched.
    assert crew_api_conversations.leave_work_folders(APP) == ([folder], None)
    assert os.listdir(folder) == ["unrelated.txt"]


def test_a_record_at_its_limit_refuses_a_new_folder_and_keeps_its_rows(
    workspace_base, tmp_path, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (first,) = crew_api_conversations.workspace_roots(installed)
    record = Path(crew_api_conversations._work_folder_record(APP))
    kept = record.read_text(encoding="utf-8")
    monkeypatch.setattr(crew_api_conversations, "_WORK_FOLDER_RECORD_LIMIT", len(kept))
    # The owner moves the workspace root: a second folder would pass the limit.
    moved = tmp_path / "moved"
    moved.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)
    assert record.read_text(encoding="utf-8") == kept
    assert list(crew_api_conversations._recorded_entries(APP)) == [first]
    # A record past the limit is never read as the whole record.
    monkeypatch.setattr(crew_api_conversations, "_WORK_FOLDER_RECORD_LIMIT", len(kept) - 1)
    with pytest.raises(OSError):
        crew_api_conversations._recorded_entries(APP, strict=True)


def test_an_uninstall_names_nothing_for_an_app_with_no_work_folder(workspace_base) -> None:
    folder = workspace_base / "apps" / APP
    folder.mkdir(parents=True)
    (folder / "owner-notes").write_text("x", encoding="utf-8")
    # A folder this gateway did not make is not the App's: not named, not touched.
    assert crew_api_conversations.leave_work_folders(APP) == ([], None)
    assert os.listdir(folder) == ["owner-notes"]
    assert crew_api_conversations.leave_work_folders("missing-app") == ([], None)


def test_an_unreadable_work_folder_record_is_named_and_withdrawn(
    workspace_base, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)

    def unreadable(app, *, strict=False):
        raise OSError("the work folder record cannot be read")

    with monkeypatch.context() as mp:
        mp.setattr(crew_api_conversations, "_recorded_entries", unreadable)
        named = crew_api_conversations.leave_work_folders(APP)
    # The warning names the record where it now is, set aside.
    assert named == ([f"the folders listed in {_left_record(APP)}"], None)
    # Withdrawn all the same: a later App under the name is not granted the folder.
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)


def test_a_record_that_cannot_be_renamed_is_still_withdrawn(workspace_base, monkeypatch) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)

    def full(src, dst):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", full)
        assert crew_api_conversations.leave_work_folders(APP) == ([folder], None)
    assert not os.path.exists(crew_api_conversations._work_folder_record(APP))
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)


def test_a_record_that_cannot_be_withdrawn_is_named(workspace_base, monkeypatch) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    record = crew_api_conversations._work_folder_record(APP)

    def read_only(*args, **kwargs):
        raise OSError(30, "Read-only file system")

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", read_only)
        mp.setattr(os, "unlink", read_only)
        assert crew_api_conversations.leave_work_folders(APP) == ([folder], record)


def test_a_removed_record_is_synced_after_the_unlink(workspace_base, monkeypatch) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    record = crew_api_conversations._work_folder_record(APP)
    synced: list[tuple[str, bool]] = []

    def full(src, dst):
        raise OSError(28, "No space left on device")

    def sync(path, **kwargs):
        synced.append((str(path), os.path.exists(record)))

    with monkeypatch.context() as mp:
        mp.setattr(crew_api_conversations, "rename_with_retry", full)
        mp.setattr(crew_api_conversations, "fsync_dir", sync)
        assert crew_api_conversations.leave_work_folders(APP) == ([folder], None)
    assert not os.path.exists(record)
    assert synced == [(os.path.dirname(record), False)]


def test_a_withdrawal_that_cannot_be_synced_is_named(workspace_base, monkeypatch) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    record = crew_api_conversations._work_folder_record(APP)

    def failing(path, **kwargs):
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as mp:
        mp.setattr(crew_api_conversations, "fsync_dir", failing)
        assert crew_api_conversations.leave_work_folders(APP) == ([folder], record)


def test_a_copy_of_a_work_folder_under_a_new_root_grants_no_folder(
    workspace_base, tmp_path, monkeypatch
) -> None:
    import shutil

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # The owner copies the folder, mark and all, under a new workspace root.
    moved = (tmp_path / "moved").resolve()
    shutil.copytree(folder, moved / "apps" / APP)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    # The copy carries the mark but not the gateway's record, so it grants no folder.
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break")
@pytest.mark.parametrize("brk", ["\n", "\r"])
def test_a_work_folder_path_with_a_line_break_is_refused(tmp_path, monkeypatch, brk) -> None:
    base = (tmp_path / f"work{brk}space").resolve()
    base.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(base))
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"
    # Refused before the mark: a later first use is not held by a mark it cannot match.
    assert not os.path.lexists(base / "apps" / APP / crew_api_conversations.WORK_FOLDER_MARK)


def test_a_junction_at_the_work_folder_is_not_granted(workspace_base, monkeypatch) -> None:
    from kiro_crew import platform_compat

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # On Windows lstat reports a junction as a directory; it names another folder.
    monkeypatch.setattr(
        platform_compat,
        "lstat_is_name_surrogate",
        lambda info: info.st_ino == os.lstat(folder).st_ino,
    )
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)


def _no_links(src, dst):
    raise OSError(1, "Operation not permitted")


def test_a_filesystem_without_hard_links_gets_a_whole_mark_on_windows(
    workspace_base, monkeypatch
) -> None:
    monkeypatch.setattr(os, "link", _no_links)
    monkeypatch.setattr(crew_api_conversations, "_RENAME_KEEPS_TARGET", True)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]
    assert crew_api_conversations.workspace_roots(installed) == (folder,)


def test_a_filesystem_without_hard_links_leaves_no_mark_elsewhere(
    workspace_base, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    with monkeypatch.context() as mp:
        mp.setattr(os, "link", _no_links)
        mp.setattr(crew_api_conversations, "_RENAME_KEEPS_TARGET", False)
        with pytest.raises(WorkspaceRefused):
            crew_api_conversations.workspace_roots(installed)
    # No mark, whole or cut off, is left at the name, so a later first use starts clean.
    assert os.listdir(workspace_base / "apps" / APP) == []
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert os.listdir(folder) == [crew_api_conversations.WORK_FOLDER_MARK]


def test_a_record_write_cut_off_by_a_full_disk_is_recorded_on_retry(
    workspace_base, monkeypatch
) -> None:
    record = crew_api_conversations._work_folder_record(APP)
    os.makedirs(os.path.dirname(record), exist_ok=True)
    earlier = os.path.join(str(workspace_base), "old-root", "apps", APP)
    # An earlier row, then a row a full disk cut off partway.
    Path(record).write_text(f"{earlier}\t1\t2\n{earlier}2\t", encoding="utf-8")

    def full(path, content, **kwargs):
        raise OSError(28, "No space left on device")

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    with monkeypatch.context() as mp:
        mp.setattr(crew_api_conversations, "atomic_write", full)
        with pytest.raises(WorkspaceRefused):
            crew_api_conversations.workspace_roots(installed)
    assert os.listdir(workspace_base / "apps" / APP) == []  # no mark without a record
    (folder,) = crew_api_conversations.workspace_roots(installed)
    assert sorted(crew_api_conversations._recorded_entries(APP)) == sorted([earlier, folder])
    assert crew_api_conversations.workspace_roots(installed) == (folder,)


def test_the_mark_fallback_never_replaces_another_gateways_mark(
    workspace_base, monkeypatch
) -> None:
    mark = crew_api_conversations.WORK_FOLDER_MARK

    def other_gateway_first(src, dst):
        # Another gateway publishes its mark first; this filesystem has no hard links.
        Path(dst).write_text("worker-app\n/other/data-home\n", encoding="utf-8")
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", other_gateway_first)
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    folder = workspace_base / "apps" / APP
    assert (folder / mark).read_text(encoding="utf-8") == "worker-app\n/other/data-home\n"


def test_a_copy_put_at_the_work_folders_name_is_not_granted(workspace_base) -> None:
    import shutil

    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # The owner replaces the folder with a copy, mark included.
    shutil.copytree(folder, folder + "-copy")
    shutil.rmtree(folder)
    rename_with_retry(folder + "-copy", folder)
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(installed)


def test_a_work_folder_whose_device_number_changed_stays_the_apps(workspace_base) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    # A remount (btrfs subvolume, NFS, a bind mount) reports another st_dev, same inode.
    info = os.lstat(folder)
    os.unlink(crew_api_conversations._work_folder_record(APP))
    with crew_api_conversations._WORK_FOLDER_LOCK:
        crew_api_conversations._remember_work_folder(folder, APP, (info.st_dev + 1, info.st_ino))
    record = Path(crew_api_conversations._work_folder_record(APP)).read_text(encoding="utf-8")
    assert crew_api_conversations.workspace_roots(installed) == (folder,)
    # Granted on the inode alone, it is never recorded again under the new number.
    assert (
        Path(crew_api_conversations._work_folder_record(APP)).read_text(encoding="utf-8") == record
    )


def test_a_linked_work_folder_gives_no_working_directory(workspace_base, tmp_path) -> None:
    shared = tmp_path / "shared"
    (shared / "proj").mkdir(parents=True)
    (workspace_base / "apps").mkdir()
    make_dir_link(workspace_base / "apps" / APP, shared)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    # Nothing was made through the link.
    assert sorted(os.listdir(shared)) == ["proj"]


def test_a_linked_apps_container_makes_nothing_through_it(workspace_base, tmp_path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    make_dir_link(workspace_base / "apps", elsewhere)
    with pytest.raises(WorkspaceRefused):
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert os.listdir(elsewhere) == []


@pytest.mark.parametrize("tree", ["apps", "app-sources"])
def test_a_workspace_root_inside_an_apps_files_gives_no_work_folder(monkeypatch, tree) -> None:
    from kiro_crew.config.paths import config_dir

    # Inside an App's own files, which its uninstall deletes whole.
    inside = config_dir() / tree / "other-app" / "data" / "workspace"
    inside.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(inside))
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"
    assert os.listdir(inside) == []


def test_an_apps_files_reached_by_another_name_give_no_work_folder(tmp_path, monkeypatch) -> None:
    from kiro_crew.config.paths import config_dir

    apps = config_dir() / "apps"
    apps.mkdir(parents=True, exist_ok=True)
    # A bind mount of the apps tree, or its name in another letter case on a disk
    # that ignores case: another path, the same folder.
    alias = Path(os.path.realpath(tmp_path)) / "alias"
    alias.mkdir()
    real_stat = os.stat

    def same_folder(path, *args, **kwargs):
        return real_stat(apps if os.fspath(path) == str(alias) else path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", same_folder)
    inside = str(alias / "other-app" / "data" / "workspace" / "apps" / APP)
    assert crew_api_conversations._inside_app_trees(inside, config_dir())
    assert not crew_api_conversations._inside_app_trees(str(tmp_path / "elsewhere"), config_dir())


def test_a_lookup_that_read_the_grant_before_an_uninstall_makes_nothing(workspace_base) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    # The uninstall removed the App and withdrew its (empty) record after this lookup
    # read the grant.
    _install(APP).unlink()
    assert crew_api_conversations.leave_work_folders(APP) == ([], None)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    assert not os.path.lexists(workspace_base / "apps" / APP)
    assert list(crew_api_conversations._recorded_entries(APP)) == []


def test_an_uninstall_that_lands_while_the_folder_is_made_leaves_no_grant(
    workspace_base, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    real_remember = crew_api_conversations._remember_work_folder

    def uninstall_then_remember(folder, app, identity=None):
        # A CLI uninstall in its own process, which has a lock of its own: the App
        # goes, then its record is read before this lookup writes it, so the
        # uninstall withdraws nothing.
        _install(APP).unlink()
        with monkeypatch.context() as mp:
            mp.setattr(crew_api_conversations, "_WORK_FOLDER_LOCK", threading.Lock())
            assert crew_api_conversations.leave_work_folders(APP) == ([], None)
        return real_remember(folder, app, identity)

    monkeypatch.setattr(crew_api_conversations, "_remember_work_folder", uninstall_then_remember)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    assert list(crew_api_conversations._recorded_entries(APP)) == []


def test_a_keep_data_uninstall_during_a_lookup_keeps_the_recorded_folder(
    workspace_base, monkeypatch
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (folder,) = crew_api_conversations.workspace_roots(installed)
    real_mark = crew_api_conversations._mark_work_folder

    def mark_then_uninstall(folder, app, added):
        real_mark(folder, app, added)
        # A Keep Data uninstall removes the App and keeps its work folder record.
        _install(APP).unlink()

    monkeypatch.setattr(crew_api_conversations, "_mark_work_folder", mark_then_uninstall)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    assert list(crew_api_conversations._recorded_entries(APP)) == [folder]


def test_a_keep_data_uninstall_during_a_lookup_withdraws_only_the_new_row(
    workspace_base, monkeypatch, tmp_path
) -> None:
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    (older,) = crew_api_conversations.workspace_roots(installed)
    moved = tmp_path.resolve() / "moved"
    moved.mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(moved))
    real_remember = crew_api_conversations._remember_work_folder

    def remember_then_uninstall(folder, app, identity=None):
        added = real_remember(folder, app, identity)
        _install(APP).unlink()  # Keep Data: the record is left as it is
        return added

    monkeypatch.setattr(crew_api_conversations, "_remember_work_folder", remember_then_uninstall)
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(installed)
    assert caught.value.code == "workspace_not_granted"
    assert list(crew_api_conversations._recorded_entries(APP)) == [older]
    # Reinstalled, the App gets the folder this lookup had marked: no mark is left
    # there without its row.
    monkeypatch.setattr(crew_api_conversations, "_remember_work_folder", real_remember)
    _install(APP)
    (newer,) = crew_api_conversations.workspace_roots(installed)
    assert newer.startswith(str(moved))
    assert sorted(crew_api_conversations._recorded_entries(APP)) == sorted([older, newer])


def test_a_work_folder_that_cannot_be_made_is_refused_not_a_crash(workspace_base) -> None:
    (workspace_base / "apps").write_text("not a folder", encoding="utf-8")
    with pytest.raises(WorkspaceRefused) as caught:
        crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_INSTALLED, app=APP))
    assert caught.value.code == "workspace_not_granted"


@pytest.mark.parametrize("suffix", ["/", "//x"])
def test_the_refusal_of_an_unnormal_path_names_separators(root, suffix) -> None:
    for workdir, roots in ((root + suffix, [root]), (root, [root + suffix])):
        with pytest.raises(session_mounts.WorkspaceRefused, match="no redundant separator"):
            session_mounts.check_workspace(workdir, roots)
