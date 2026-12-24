"""Tests for turning a saved Coder profile into a prepared remote session."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew import session_environment as se
from kiro_crew.coder import client as client_mod
from kiro_crew.coder import remote_worker, session_browse, session_launch
from kiro_crew.coder.client import CoderClientError, CoderWorkspace
from kiro_crew.config import live, paths
from kiro_crew.platform_compat import file_lock
from kiro_crew.remote_session import workspace_tools as wt
from kiro_crew.session_allocation_parts import get_or_create
from kiro_crew.session_environment import SessionEnvironmentUnavailable
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    # Session Environments are reachable only with the developer flag.
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


URL = "https://coder.example"
# PEM framing for synthetic key fixtures, assembled the way the suite's other
# credential tests build it; the bodies these wrap are random, never a real key.
_PEM_DASHES = "-" * 5
PEM_BEGIN_RSA = f"{_PEM_DASHES}BEGIN RSA PRIVATE KEY{_PEM_DASHES}"
PEM_END_RSA = f"{_PEM_DASHES}END RSA PRIVATE KEY{_PEM_DASHES}"


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(asyncio.wait_for(fn(*args, **kwargs), 30))

    return wrapper


def _config(**overrides):
    profile = SimpleNamespace(id="dev", name="Dev", template="micro", workdir="/workspace/app")
    values = {"coder_url": URL, "profiles": [profile]}
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeCoder:
    def __init__(self, *, owner="devuser", owner_id="u-1", workspaces=None, signed_in=True):
        self.owner, self.owner_id, self.signed_in = owner, owner_id, signed_in
        self.workspaces = dict(workspaces or {})
        self.calls: list[str] = []

    async def current_user(self):
        if not self.signed_in:
            raise CoderClientError("signed out")
        return self.owner, self.owner_id

    async def get_workspace(self, name):
        self.calls.append(f"get {name}")
        return self.workspaces.get(name)

    async def create_workspace(self, *, name, template, preset, stop_after_minutes):
        self.calls.append(f"create {name} {template} {stop_after_minutes}m")
        ws = CoderWorkspace(f"uuid-{name}", name, self.owner_id, template, "running", "")
        self.workspaces[name] = ws
        return ws

    async def start_workspace(self, name):
        self.calls.append(f"start {name}")
        ws = self.workspaces[name]
        self.workspaces[name] = CoderWorkspace(ws.uuid, name, ws.owner, ws.template, "running", "")
        return self.workspaces[name]


def _envs(tmp_path, fake, config=None):
    return session_launch.CoderSessionEnvironments(
        config or _config(), tmp_path, coder_bin="coder", client_factory=lambda b, u: fake
    )


def _home(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)


def _choices(tmp_path):
    return session_launch.SessionEnvironmentChoices(tmp_path / "coder" / "session-choices.json")


async def _remote(tmp_path, monkeypatch, key):
    """A prepared remote ``key`` on the live config; returns the workspace name."""
    _home(monkeypatch, tmp_path)
    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(session_environments=_config()))
    monkeypatch.setattr(session_launch, "resolve_coder_bin", lambda: "coder")
    fake = FakeCoder()
    prepared = await _envs(tmp_path, fake).prepare(key, "dev")
    monkeypatch.setattr(session_launch.CoderSessionEnvironments, "_client", lambda self: fake)
    _choices(tmp_path).set(key, "dev")
    return prepared.workspace


@sync
async def test_first_prepare_reserves_then_creates_with_autostop(tmp_path):
    fake = FakeCoder()
    prepared = await _envs(tmp_path, fake).prepare("sess-a", "dev")
    assert prepared.workdir == "/workspace/app"
    assert prepared.workspace.startswith("crewenv-devuser-")
    assert any(c.startswith("create ") and c.endswith(" 60m") for c in fake.calls)
    assert prepared.launch.shell.argv("true")[:6] == [
        "coder",
        "--url",
        URL,
        "ssh",
        "--disable-autostart",
        prepared.workspace,
    ]
    binding = _envs(tmp_path, fake).registry.get_by_session("sess-a")
    assert binding.workspace_uuid == f"uuid-{prepared.workspace}" and binding.state == "running"


@sync
async def test_second_prepare_reuses_and_starts_a_stopped_workspace(tmp_path):
    fake = FakeCoder()
    first = await _envs(tmp_path, fake).prepare("sess-a", "dev")
    fake.workspaces[first.workspace] = replace(fake.workspaces[first.workspace], status="stopped")
    fake.calls.clear()
    second = await _envs(tmp_path, fake).prepare("sess-a", "dev")
    assert second.workspace == first.workspace
    assert fake.calls == [f"get {first.workspace}", f"start {first.workspace}"]


@pytest.mark.parametrize(
    "field, value, reason",
    [("owner", "mallory", "another Coder user"), ("uuid", "other-uuid", "names another")],
)
@sync
async def test_refuses_a_workspace_whose_identity_changed(tmp_path, field, value, reason):
    fake = FakeCoder()
    first = await _envs(tmp_path, fake).prepare("sess-a", "dev")
    fake.workspaces[first.workspace] = replace(fake.workspaces[first.workspace], **{field: value})
    with pytest.raises(SessionEnvironmentUnavailable, match=reason):
        await _envs(tmp_path, fake).prepare("sess-a", "dev")


@sync
async def test_rebound_workspace_is_refused_before_start(tmp_path):
    for field, value, reason in [
        ("uuid", "replacement", "names another"),
        ("owner", "another-user", "another Coder user"),
        ("template", "another-template", "different template"),
    ]:
        for status in ("stopped", "failed", "canceled"):
            fake = FakeCoder()
            envs = _envs(tmp_path / field / status, fake)
            first = await envs.prepare("sess-a", "dev")
            replacement = replace(fake.workspaces[first.workspace], status=status, **{field: value})
            fake.workspaces[first.workspace] = replacement
            fake.calls.clear()
            with pytest.raises(SessionEnvironmentUnavailable, match=reason):
                await envs.prepare("sess-a", "dev")
            assert fake.calls == [f"get {first.workspace}"]
            assert fake.workspaces[first.workspace] == replacement


@sync
async def test_workspace_identity_is_checked_again_after_start(tmp_path, monkeypatch):
    fake = FakeCoder()
    envs = _envs(tmp_path, fake)
    first = await envs.prepare("sess-a", "dev")
    original = fake.workspaces[first.workspace]
    fake.workspaces[first.workspace] = replace(original, status="stopped")
    start = AsyncMock(return_value=replace(original, uuid="replacement"))
    monkeypatch.setattr(fake, "start_workspace", start)
    with pytest.raises(SessionEnvironmentUnavailable, match="names another"):
        await envs.prepare("sess-a", "dev")
    start.assert_awaited_once_with(first.workspace)
    assert envs.registry.get_by_session("sess-a").workspace_uuid == original.uuid


@sync
async def test_never_recreates_a_workspace_deleted_outside_crew(tmp_path):
    fake = FakeCoder()
    first = await _envs(tmp_path, fake).prepare("sess-a", "dev")
    del fake.workspaces[first.workspace]
    with pytest.raises(SessionEnvironmentUnavailable, match="deleted outside"):
        await _envs(tmp_path, fake).prepare("sess-a", "dev")


@sync
async def test_signed_out_and_unknown_profile_and_no_url_are_clear_errors(tmp_path):
    with pytest.raises(SessionEnvironmentUnavailable, match="coder login"):
        await _envs(tmp_path, FakeCoder(signed_in=False)).prepare("s", "dev")
    with pytest.raises(SessionEnvironmentUnavailable, match="not configured"):
        await _envs(tmp_path, FakeCoder()).prepare("s", "nope")
    with pytest.raises(SessionEnvironmentUnavailable, match="Coder URL"):
        await _envs(tmp_path, FakeCoder(), _config(coder_url="")).prepare("s", "dev")


def test_choices_round_trip_owner_only_and_fail_closed(tmp_path):
    path = tmp_path / "coder" / "session-choices.json"
    choices = session_launch.SessionEnvironmentChoices(path)
    assert choices.get("k") is None
    choices.set("k", "dev")
    assert choices.get("k") == "dev"
    if hasattr(os, "getuid"):
        assert path.stat().st_mode & 0o077 == 0
    choices.set("k", None)
    assert choices.get("k") is None
    with pytest.raises(ValueError):
        choices.set("k", "bad id; rm")
    choices.set("bound", "dev")
    path.write_text("{not json")
    # Fail closed for a session that was bound; one that never was runs here.
    with pytest.raises(SessionEnvironmentUnavailable):
        choices.get("bound")
    assert choices.get("k") is None


@sync
async def test_prepare_for_session_is_none_without_a_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _home(monkeypatch, tmp_path)
    assert await session_launch.prepare_for_session("sess-a") is None
    assert await session_launch.prepare_for_session(None) is None


#: A choice row an older build wrote for a chat on Kiro Cloud Sessions (removed).
_CLOUD_ROW = {"provider": "kiro_cloud", "configuration": "cloud", "cloud_session": "kas-sid-1"}


@sync
async def test_a_chat_bound_to_the_removed_kiro_cloud_is_refused_before_compute(
    tmp_path, monkeypatch
):
    """Its conversation lives in Kiro's cloud, so it is neither run here nor moved
    to another provider, even when a Coder profile now has its id."""
    _home(monkeypatch, tmp_path)
    profile = SimpleNamespace(id="cloud", name="C", template="micro", workdir="/w")
    monkeypatch.setattr(
        live, "snapshot", lambda: SimpleNamespace(session_environments=_config(profiles=[profile]))
    )
    _choices(tmp_path)._write({"dashboard:c": dict(_CLOUD_ROW)})
    checked: list[int] = []
    with pytest.raises(SessionEnvironmentUnavailable) as refused:
        await session_launch.prepare_for_session(
            "dashboard:c", before_compute=lambda: checked.append(1)
        )
    assert str(refused.value) == session_launch.KIRO_CLOUD_REMOVED
    assert "Settings" not in str(refused.value)
    assert checked == []


def test_a_kiro_cloud_row_is_never_written_and_its_subagent_carries_no_cloud_session(tmp_path):
    choices = _choices(tmp_path)
    with pytest.raises(ValueError):
        choices.set("dashboard:new", "cloud", "kiro_cloud")
    choices._write({"dashboard:c": dict(_CLOUD_ROW), "subagent:s": dict(_CLOUD_ROW)})
    # A subagent of such a chat follows it (and is refused the same way), but no
    # Kiro cloud session id is carried onto its row any more.
    assert choices.inherit("subagent:s", "dashboard:c") == "cloud"
    row = json.loads((tmp_path / "coder" / "session-choices.json").read_text())["sessions"][
        "subagent:s"
    ]
    assert row == {"provider": "kiro_cloud", "configuration": "cloud", "parent": "dashboard:c"}


@sync
async def test_a_subagent_start_reports_provisioning_on_itself_not_its_root(tmp_path, monkeypatch):
    root, child = "dashboard:root-p", "subagent:child-p"
    workspace = await _remote(tmp_path, monkeypatch, root)
    fake = session_launch.CoderSessionEnvironments._client(None)
    fake.workspaces[workspace] = replace(fake.workspaces[workspace], status="stopped")
    assert _choices(tmp_path).inherit(child, root) == "dev"
    se.clear_start_stage(root)
    se.clear_start_stage(child)
    try:
        prepared = await session_launch.prepare_for_session(child)
        assert prepared.workspace == workspace
        assert f"start {workspace}" in fake.calls
        # The child's start clears only its own key, so the root must hold none.
        assert se.start_progress(root) is None
        assert se.start_progress(child)["stage"] == "provisioning"
    finally:
        se.clear_start_stage(root)
        se.clear_start_stage(child)


@sync
async def test_pool_bypass_reads_the_choice_and_fails_closed(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    assert await get_or_create._session_runs_remotely("k") is False
    _choices(tmp_path).set("k", "dev")
    assert await get_or_create._session_runs_remotely("k") is True
    assert await get_or_create._session_runs_remotely("other") is False
    (tmp_path / "coder" / "session-choices.json").write_text(json.dumps({"version": 9}))
    assert await get_or_create._session_runs_remotely("k") is True
    assert await get_or_create._session_runs_remotely("other") is False


@sync
async def test_login_runner_drops_an_empty_token(tmp_path, monkeypatch):
    seen = {}

    async def fake_run(self, argv, env, cwd):
        seen.update(env)
        assert cwd == tmp_path
        return b"ok"

    monkeypatch.setattr(session_launch.CoderClient, "_run", fake_run)
    await session_launch._login_runner(
        ["coder"], {"CODER_SESSION_TOKEN": "", "CODER_URL": URL}, tmp_path
    )
    assert "CODER_SESSION_TOKEN" not in seen and seen["CODER_URL"] == URL


@sync
async def test_lifecycle_and_guest_commands_authenticate_the_same_way(tmp_path, monkeypatch):
    # An inherited, expired CODER_SESSION_TOKEN must not reach `coder ssh` when the
    # lifecycle calls ignore it: both use the CLI's stored login.
    from kiro_crew.coder import remote_worker

    for name, value in (
        ("CODER_SESSION_TOKEN", "expired"),
        ("CODER_URL", "https://other.example.test"),
        ("CODER_CONFIG_DIR", "/elsewhere"),
    ):
        monkeypatch.setenv(name, value)
    seen = {}

    async def fake_run(self, argv, env, cwd):
        seen.update(env)
        return b"ok"

    monkeypatch.setattr(session_launch.CoderClient, "_run", fake_run)
    client = session_launch.CoderClient(
        "coder", URL, "", tmp_path, runner=session_launch._login_runner
    )
    await client._runner(["coder"], client._env(), tmp_path)
    guest = remote_worker._scrubbed_env()
    for name in ("CODER_SESSION_TOKEN", "CODER_CONFIG_DIR"):
        assert name not in seen and name not in guest
    assert "CODER_URL" not in guest  # the dial names the verified deployment itself
    assert guest.get("PATH") == os.environ.get("PATH")


@sync
async def test_login_runner_accepts_coder_json_larger_than_the_guest_cap(tmp_path):
    # `coder list` JSON can exceed the 64 KB guest cap; the Coder client's bound applies.
    big = 200 * 1024
    out = await session_launch._login_runner(
        [sys.executable, "-c", f"import sys; sys.stdout.write('x' * {big})"], {}, tmp_path
    )
    assert len(out) == big > remote_worker._OUTPUT_MAX
    with pytest.raises(remote_worker.RemoteWorkerError, match="too much data"):
        await remote_worker.run_collect([sys.executable, "-c", f"print('x' * {big})"], b"", None)


@pytest.mark.parametrize("returncode", [0, 7])
@sync
async def test_login_runner_discards_stderr_and_bounds_stdout(
    tmp_path, monkeypatch, caplog, returncode
):
    secret = b"unlabelled-credential-canary"
    stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
    stdout.feed_data(b"x" * 1024)
    stdout.feed_eof()
    stderr.feed_data(secret * 1024)
    stderr.feed_eof()
    process = SimpleNamespace(
        stdout=stdout,
        stderr=stderr,
        wait=AsyncMock(return_value=returncode),
        returncode=returncode,
        communicate=AsyncMock(return_value=(b"x" * 1024, secret * 1024)),
    )
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(client_mod, "create_subprocess_limited", spawn)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(client_mod, "_OUTPUT_MAX_BYTES", 64)
    drains = []
    original_drain = session_launch.CoderClient._drain_bounded

    async def drain(stream, limit):
        result = await original_drain(stream, limit)
        drains.append((stream, limit, result))
        return result

    monkeypatch.setattr(session_launch.CoderClient, "_drain_bounded", staticmethod(drain))
    reason = r"failed \(exit 7\)" if returncode else "returned too much data"
    with pytest.raises(CoderClientError, match=reason) as exc:
        await session_launch._login_runner(["coder", "list"], {}, tmp_path)
    assert secret.decode() not in str(exc.value) + caplog.text
    assert exc.value.__cause__ is None
    assert (stderr, 0, (b"", True)) in drains
    assert (stdout, 64, (b"x" * 64, True)) in drains
    assert stderr.at_eof() and stdout.at_eof()
    assert spawn.call_args.kwargs["cwd"] == str(tmp_path)


def test_start_progress_reports_stage_and_total_elapsed_then_clears():
    se.clear_start_stage("sess-p")
    assert se.start_progress("sess-p") is None
    se.report_start_stage("sess-p", "checking")
    se.report_start_stage("sess-p", "bogus")  # unknown stages are ignored
    se.report_start_stage("", "checking")  # keyless reports are ignored
    assert se.start_progress("sess-p")["stage"] == "checking"
    se.report_start_stage("sess-p", "provisioning")
    progress = se.start_progress("sess-p")
    assert progress["stage"] == "provisioning"
    assert progress["elapsed_s"] >= progress["stage_elapsed_s"] >= 0
    se.clear_start_stage("sess-p")
    assert se.start_progress("sess-p") is None


def test_a_stage_reported_again_keeps_its_clock(monkeypatch):
    """A wait for a runner reports its stage on every poll; its timer must keep counting."""
    key = "sess-clock"
    now = [100.0]
    monkeypatch.setattr(se.time, "monotonic", lambda: now[0])
    se.clear_start_stage(key)
    try:
        se.report_start_stage(key, "waiting_for_runner")
        now[0] = 130.0
        se.report_start_stage(key, "waiting_for_runner")
        assert se.start_progress(key)["stage_elapsed_s"] == 30.0
        se.report_start_stage(key, "provisioning")  # a new stage starts its own clock
        now[0] = 135.0
        assert se.start_progress(key)["stage_elapsed_s"] == 5.0
        assert se.start_progress(key)["elapsed_s"] == 35.0
    finally:
        se.clear_start_stage(key)


def test_start_progress_lists_every_stage_entered_even_between_polls():
    """A stage can finish between polls; a skipped stage is one never entered."""
    key = "sess-entered"
    se.clear_start_stage(key)
    try:
        for stage in ("checking", "connecting", "connecting", "starting_agent"):
            se.report_start_stage(key, stage)
        progress = se.start_progress(key)
        assert progress["stage"] == "starting_agent"
        # In order, once each; provisioning never ran.
        assert progress["entered"] == ["checking", "connecting", "starting_agent"]
    finally:
        se.clear_start_stage(key)
    # A new start begins a new list.
    se.report_start_stage(key, "checking")
    try:
        assert se.start_progress(key)["entered"] == ["checking"]
    finally:
        se.clear_start_stage(key)


def test_a_start_for_a_session_already_attached_here_is_a_reconnect():
    key = "sess-reconnect"
    se.clear_start_stage(key)
    se.forget_remote_workspace(key)
    try:
        se.report_start_stage(key, "checking")
        assert se.start_progress(key)["reconnect"] is False  # first connection
        se.remember_remote_workspace(key, "Dev", "/w")  # attached mid-start
        se.report_start_stage(key, "starting_agent")
        assert se.start_progress(key)["reconnect"] is False  # decided at start
        se.clear_start_stage(key)
        se.report_start_stage(key, "checking")  # a later restart reconnects
        assert se.start_progress(key)["reconnect"] is True
    finally:
        se.clear_start_stage(key)
        se.forget_remote_workspace(key)


def test_a_live_parents_placement_outlasts_the_runtimes_that_end_around_it(monkeypatch):
    # Admission reads a parent's placement from this bounded table; each entry
    # leaves when its own runtime ends, so ended runtimes never evict a live one.
    monkeypatch.setattr(se, "_remote_workspaces", {})
    monkeypatch.setattr(se, "_remote_workspace_owners", {})
    parent, replacement = object(), object()
    se.remember_remote_workspace("dash:parent", "Dev", "/w", owner=parent)
    for n in range(se._REMOTE_WORKSPACES_MAX + 10):
        runtime = object()
        se.remember_remote_workspace(f"dash:other-{n}", "Dev", "/w", owner=runtime)
        se.forget_remote_workspace(f"dash:other-{n}", owner=runtime)
    assert se.remote_workspace_for("dash:parent") == ("Dev", "/w")
    # A replacement runtime took the entry: the old one's end leaves it alone.
    se.remember_remote_workspace("dash:parent", "Dev", "/w", owner=replacement)
    se.forget_remote_workspace("dash:parent", owner=parent)
    assert se.remote_workspace_for("dash:parent") == ("Dev", "/w")
    se.forget_remote_workspace("dash:parent", owner=replacement)
    assert se.remote_workspace_for("dash:parent") is None


def test_a_resume_respawn_keeps_the_sessions_health_read(monkeypatch):
    # Resume recovery reuses the prepared environment and registers no read; the
    # dead runtime's end-watcher can fire before the replacement remembers the
    # workspace, so that runtime's own end must not drop the session's read.
    monkeypatch.setattr(se, "_remote_workspaces", {})
    monkeypatch.setattr(se, "_remote_workspace_owners", {})
    monkeypatch.setattr(se, "_health_readers", {})

    async def reader(key):
        return {}

    dead, replacement = object(), object()
    se.register_remote_health("dash:s", reader)
    se.remember_remote_workspace("dash:s", "Dev", "/w", owner=dead)
    se.forget_remote_workspace("dash:s", owner=dead)
    se.remember_remote_workspace("dash:s", "Dev", "/w", owner=replacement)
    assert se._health_readers["dash:s"] is reader
    # A session that now runs on this machine drops it.
    se.forget_remote_workspace("dash:s")
    assert "dash:s" not in se._health_readers


def test_start_progress_is_bounded():
    for i in range(se._START_PROGRESS_MAX + 10):
        se.report_start_stage(f"leak-{i}", "checking")
    try:
        assert len(se._start_progress) <= se._START_PROGRESS_MAX
    finally:
        for i in range(se._START_PROGRESS_MAX + 10):
            se.clear_start_stage(f"leak-{i}")


@sync
async def test_prepare_reports_provisioning_only_when_compute_must_start(tmp_path, monkeypatch):
    fake = FakeCoder()
    seen: list[str] = []
    monkeypatch.setattr(session_launch, "report_start_stage", lambda key, stage: seen.append(stage))
    await _envs(tmp_path, fake).prepare("sess-q", "dev")  # creates
    assert seen == ["provisioning"]
    seen.clear()
    await _envs(tmp_path, fake).prepare("sess-q", "dev")  # already running
    assert seen == []


def test_subagent_inherits_the_root_owner_and_a_local_parent_writes_nothing(tmp_path):
    choices = session_launch.SessionEnvironmentChoices(tmp_path / "choices.json")
    assert choices.inherit("sub-1", "dashboard:local") is None
    assert not (tmp_path / "choices.json").exists()
    choices.set("dashboard:root", "dev")
    assert choices.inherit("sub-1", "dashboard:root") == "dev"
    assert choices.resolve("sub-1") == ("dev", "dashboard:root")
    # A subagent of a subagent lands in the ROOT session's workspace.
    assert choices.inherit("sub-2", "sub-1") == "dev"
    assert choices.resolve("sub-2") == ("dev", "dashboard:root")
    assert choices.get("sub-2") == "dev"
    with pytest.raises(ValueError):
        choices.inherit("dashboard:root", "dashboard:root")


def test_a_malformed_inheritance_row_fails_closed(tmp_path):
    path = tmp_path / "choices.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "sessions": {"sub": {"provider": "coder", "configuration": "dev", "parent": 7}},
            }
        )
    )
    with pytest.raises(SessionEnvironmentUnavailable):
        session_launch.SessionEnvironmentChoices(path).resolve("sub")


@pytest.mark.parametrize(
    "row",
    [
        {"provider": "coder", "configuration": None},
        {"provider": "coder"},
        {"provider": "coder", "configuration": "../x"},
        {"provider": "other", "configuration": "dev"},
        "dev",
    ],
)
def test_a_malformed_row_refuses_rather_than_running_locally(tmp_path, row):
    # Only a remote choice writes a row, so one this build cannot read must not
    # silently hand a bound session the gateway's own tools.
    choices = session_launch.SessionEnvironmentChoices(tmp_path / "choices.json")
    choices.set("dashboard:a", "dev")
    raw = json.loads(choices.path.read_text())
    raw["sessions"]["dashboard:a"] = row
    choices.path.write_text(json.dumps(raw))
    with pytest.raises(SessionEnvironmentUnavailable, match="invalid"):
        choices.resolve("dashboard:a")
    assert choices.resolve("dashboard:other") is None


def test_a_nested_continuation_keeps_the_root_workspace_after_its_parent_ends(tmp_path):
    """Root -> A -> B; A and B finish; B's continuation re-inherits from A."""
    choices = session_launch.SessionEnvironmentChoices(tmp_path / "choices.json")
    choices.set("dashboard:root", "dev")
    assert choices.inherit("subagent:a", "dashboard:root") == "dev"
    assert choices.inherit("subagent:b", "subagent:a") == "dev"
    choices.forget_inherited("subagent:b")
    choices.forget_inherited("subagent:a")
    assert choices.inherit("subagent:b", "subagent:a") == "dev"
    assert choices.resolve("subagent:b") == ("dev", "dashboard:root")


def test_a_finished_subagent_ends_only_its_inherited_row_and_ttl_prunes_it(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, session_launch)
    choices = session_launch.SessionEnvironmentChoices(tmp_path / "choices.json")
    assert choices.forget_inherited("sub-1") is False  # no file, no lock dir
    choices.set("dashboard:root", "dev")
    choices.inherit("sub-1", "dashboard:root")
    assert choices.forget_inherited("sub-1") is True
    assert choices.resolve("sub-1") == ("dev", "dashboard:root")  # kept for continuations
    clock.advance(session_launch.ENDED_ROW_TTL_SECS + 1)
    choices.inherit("sub-2", "dashboard:root")  # any write prunes aged-out rows
    assert choices.resolve("sub-1") is None and choices.resolve("sub-2") is not None
    # A session's own choice is never an inherited row.
    assert choices.forget_inherited("dashboard:root") is False
    assert choices.get("dashboard:root") == "dev"


@sync
async def test_forget_subagent_environment_is_best_effort(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    choices = _choices(tmp_path)
    choices.set("dashboard:root", "dev")
    assert await session_launch.inherit_environment_for_subagent("dashboard:root", "sub-9")
    await session_launch.forget_subagent_environment("sub-9")
    assert "ended" in json.loads(choices.path.read_text())["sessions"]["sub-9"]
    choices.path.write_text("{not json")
    await session_launch.forget_subagent_environment("sub-9")  # logged, not raised


@sync
async def test_a_finished_subagent_drops_its_health_read(monkeypatch):
    monkeypatch.setattr(se, "_health_readers", {})
    monkeypatch.setattr(se, "_remote_memory", {})
    monkeypatch.setattr(se, "_refresh_attempted", {})

    async def reader(key):
        return {}

    se.register_remote_health("sub-done", reader)
    se.remember_remote_memory("sub-done", 1, 2)
    await session_launch.forget_subagent_environment("sub-done")
    assert "sub-done" not in se._health_readers and se.remote_memory_for("sub-done") is None


def test_ended_sessions_health_reads_never_evict_a_running_ones(monkeypatch):
    monkeypatch.setattr(se, "_health_readers", {})
    monkeypatch.setattr(se, "_remote_workspaces", {})
    monkeypatch.setattr(se, "_remote_workspace_owners", {})

    async def reader(key):
        return {}

    # The oldest entry belongs to a session whose runtime is still running.
    se.register_remote_health("dash:live", reader)
    se.remember_remote_workspace("dash:live", "Dev", "/w", owner=object())
    for n in range(se._REMOTE_WORKSPACES_MAX + 5):
        se.register_remote_health(f"dash:ended-{n}", reader)
    assert "dash:live" in se._health_readers
    assert len(se._health_readers) == se._REMOTE_WORKSPACES_MAX


@sync
async def test_prepare_waits_for_a_registry_lock_held_by_a_worker_thread(tmp_path):
    """On-loop calls would refuse while a sweeper thread briefly holds the lock."""
    fake = FakeCoder()
    envs = _envs(tmp_path, fake)
    envs.registry.path.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with envs.registry._open_lock() as fd:
            with file_lock(fd.fileno(), exclusive=True, required=True):
                held.set()
                release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        asyncio.get_running_loop().call_later(0.3, release.set)
        prepared = await envs.prepare("sess-a", "dev")
    finally:
        release.set()
        holder.join(10)
    assert envs.registry.get_by_session("sess-a").workspace_uuid == f"uuid-{prepared.workspace}"


@sync
async def test_an_inherited_session_prepares_its_owners_workspace(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    _choices(tmp_path).set("dashboard:root", "dev")
    assert await session_launch.inherit_environment_for_subagent("dashboard:root", "sub-9")
    assert not await session_launch.inherit_environment_for_subagent("dashboard:other", "sub-10")
    seen = []

    async def fake_prepare(self, key, profile, *, progress_key=None):
        seen.append((key, profile, progress_key))
        return "prepared"

    monkeypatch.setattr(session_launch.CoderSessionEnvironments, "prepare", fake_prepare)

    monkeypatch.setattr(live, "snapshot", lambda: SimpleNamespace(session_environments=_config()))
    assert await session_launch.prepare_for_session("sub-9") == "prepared"
    assert seen == [("dashboard:root", "dev", "sub-9")]
    # The [RESOURCES] refresh for this session reads its workspace through Coder.
    from kiro_crew import session_environment as se
    from kiro_crew.coder import session_browse

    try:
        assert se._health_readers["sub-9"] is session_browse.session_health
    finally:
        se.forget_remote_workspace("sub-9")
    assert await session_launch.prepare_for_session("sub-10") is None
    assert "sub-10" not in se._health_readers


def test_browse_is_read_only_and_root_confined(tmp_path):
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_bytes(b"print(1)\n")
    ws = wt.Workspace(str(root))
    listing = wt.browse(ws, {"op": "list", "path": "."})
    assert listing["entries"] == [{"name": "src", "dir": True}] and listing["path"] == "."
    read = wt.browse(ws, {"op": "read", "path": "src/a.py"})
    assert read["content"] == "print(1)\n" and read["binary"] is False
    assert "outside the workspace" in wt.browse(ws, {"op": "read", "path": "../x"})["error"]
    # No write/run op exists on this entry point, whatever is asked.
    for op in ("write", "write_file", "run_command", "edit_file"):
        assert wt.browse(ws, {"op": op, "path": "src/a.py", "content": "x"})["error"]
    assert (root / "src" / "a.py").read_text() == "print(1)\n"


@sync
async def test_browse_session_runs_the_guest_browse_through_coder(tmp_path, monkeypatch):
    await _remote(tmp_path, monkeypatch, "dashboard:remote")
    with pytest.raises(session_browse.NotRemote):
        await session_browse.browse_session("dashboard:local", "list", ".")
    seen = {}

    async def fake_run(argv, stdin, env, **limits):
        seen.update(argv=argv, stdin=stdin, limits=limits)
        return b'{"root": "/workspace/app", "path": ".", "entries": []}'

    monkeypatch.setattr(session_browse, "run_collect", fake_run)
    out = await session_browse.browse_session("dashboard:remote", "list", "src/../x; rm -rf /")
    assert out["entries"] == []
    assert seen["argv"][:5] == ["coder", "--url", URL, "ssh", "--disable-autostart"]
    # The path rides stdin as JSON, never the command line.
    assert "rm -rf" not in " ".join(seen["argv"]) and b"rm -rf" in seen["stdin"]
    assert "--browse" in seen["argv"][-1] and "/workspace/app" in seen["argv"][-1]
    with pytest.raises(ValueError):
        await session_browse.browse_session("dashboard:remote", "write", ".")
    # Machine metrics reach the dashboard only through session_health.
    # The guest's own browse has a "stats" op (test_stats_reports_numbers_only);
    # this refusal pins that the Files browse route cannot reach it.
    with pytest.raises(ValueError):
        await session_browse.browse_session("dashboard:remote", "stats", ".")


def test_write_request_saves_refuses_stale_and_stays_in_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_bytes(b"one\n")
    ws = wt.Workspace(str(root))
    assert wt.write_request(ws, {"path": "a.txt", "content": "two\n", "expected": "one\n"})["ok"]
    assert (root / "a.txt").read_text() == "two\n"
    stale = wt.write_request(ws, {"path": "a.txt", "content": "three\n", "expected": "one\n"})
    assert stale["conflict"] is True and (root / "a.txt").read_text() == "two\n"
    assert "outside" in wt.write_request(ws, {"path": "../x", "content": "x"})["error"]
    assert wt.write_request(ws, {"path": "new/b.txt", "content": "b"})["ok"]


def test_git_views_are_read_only_and_handle_non_repos(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    ws = wt.Workspace(str(root))
    assert wt.browse(ws, {"op": "git_status"})["git"] is False
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@x",
    }
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "first"]):
        subprocess.run(
            ["git", "-C", str(root), *args], check=True, env=env, timeout=FALLBACK_TIMEOUT_SECS
        )
    (root / "f.txt").write_text("x\n")
    status = wt.browse(ws, {"op": "git_status"})
    assert status["git"] is True and "?? f.txt" in status["output"]
    assert "first" in wt.browse(ws, {"op": "git_log"})["output"]
    assert wt.browse(ws, {"op": "git_bodies", "path": "../outside"})["error"]


def test_git_diff_view_does_not_run_a_repository_textconv(tmp_path):
    import shlex
    import shutil
    import subprocess
    import sys

    from kiro_crew.remote_session import workspace_tools as wt

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = tmp_path / "repo"
    root.mkdir()
    marker = tmp_path / "textconv-ran"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@x",
    }

    def git(*args):
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            env=env,
            cwd=root,
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    git("init", "-q")
    (root / ".gitattributes").write_text("*.txt diff=probe\n", newline="\n")
    (root / "f.txt").write_text("one\n", newline="\n")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    script = tmp_path / "probe.py"
    script.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
        "sys.stdout.write(open(sys.argv[1]).read())\n",
        newline="\n",
    )
    git(
        "config", "diff.probe.textconv", f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    )
    (root / "f.txt").write_text("two\n", newline="\n")
    diff = wt.browse(wt.Workspace(str(root)), {"op": "git_bodies", "path": "f.txt"})
    assert diff["git"] is True and diff["old"] == "one\n" and diff["new"] == "two\n"
    assert not marker.exists()


@pytest.mark.parametrize("op", ["git_status", "git_bodies", "git_log"])
def test_git_views_do_not_run_a_repository_filter_driver(tmp_path, op):
    import shlex
    import shutil
    import subprocess
    import sys

    from kiro_crew.remote_session import workspace_tools as wt

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = tmp_path / "repo"
    root.mkdir()
    marker = tmp_path / "filter-ran"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@x",
    }

    def git(*args):
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            env=env,
            cwd=root,
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    git("init", "-q")
    (root / ".gitattributes").write_text("*.txt filter=probe\n")
    (root / "f.txt").write_text("one\n")
    git("add", ".")
    git("commit", "-q", "-m", "first")
    script = tmp_path / "probe.py"
    script.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
        "sys.stdout.write(sys.stdin.read())\n"
    )
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    for key in ("clean", "smudge"):
        git("config", f"filter.probe.{key}", command)
    git("config", "filter.probe.required", "true")
    (root / "f.txt").write_text("two\n")
    # Bump the mtime so status must re-read the file through the index.
    os.utime(root / "f.txt", (1, 1))
    result = wt.browse(wt.Workspace(str(root)), {"op": op, "path": "f.txt"})
    assert result["git"] is True, result
    assert not marker.exists()


@pytest.mark.parametrize("op,path", [("git_status", ""), ("git_bodies", "sub")])
def test_git_views_never_run_a_submodule_filter_driver(tmp_path, op, path):
    import shlex
    import shutil
    import subprocess
    import sys

    from kiro_crew.remote_session import workspace_tools as wt

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    marker = tmp_path / "submodule-filter-ran"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@x",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(tmp_path / "empty-config"),
    }
    env.update(git_maintenance_off_entries(env))

    def git(cwd, *args):
        subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=True,
            env=env,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q")
    (seed / ".gitattributes").write_text("*.txt filter=probe\n")
    (seed / "f.txt").write_text("one\n")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "seed")
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(seed), "sub")
    git(root, "commit", "-q", "-m", "add sub")
    script = tmp_path / "probe.py"
    script.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n"
        "sys.stdout.write(sys.stdin.read())\n"
    )
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    # The driver lives only in the submodule's own config, never the superproject's.
    git(root / "sub", "config", "filter.probe.clean", command)
    (root / "sub" / "f.txt").write_text("two\n")
    os.utime(root / "sub" / "f.txt", (1, 1))
    result = wt.browse(wt.Workspace(str(root)), {"op": op, "path": path})
    assert result["git"] is True, result
    assert not marker.exists()


def _plain_git_repo(tmp_path):
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@x",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(tmp_path / "empty-config"),
    }
    env.update(git_maintenance_off_entries(env))

    def git(cwd, *args):
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=True,
            env=env,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout.decode()

    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return root, git


def test_a_diff_of_a_key_with_a_middle_line_removed_shows_no_key_line(tmp_path):
    import base64
    import secrets

    from kiro_crew.coder.session_browse import _git_diff_from_bodies
    from kiro_crew.platform import redact_via_context
    from kiro_crew.remote_session import workspace_tools as wt

    root, git = _plain_git_repo(tmp_path)
    # Random text in PEM framing, wrapped at 32 columns; never a real key.
    blob = base64.b64encode(secrets.token_bytes(600)).decode()
    body = [blob[i : i + 32] for i in range(0, len(blob), 32)]
    pem = [PEM_BEGIN_RSA, *body, PEM_END_RSA]
    (root / "id_rsa").write_text("\n".join(pem) + "\n", newline="\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "key")
    del pem[len(pem) // 2]
    (root / "id_rsa").write_text("\n".join(pem) + "\n", newline="\n")
    # The trigger is real: git's own patch carries header-free key lines that
    # the shared redactor, read a line at a time, leaves untouched.
    raw = git(root, "diff", "HEAD", "--", "id_rsa")
    hunk = [line[1:] for line in raw.split("\n") if line[:1] in " -" and line[1:] in body]
    assert hunk and all(redact_via_context(line) == line for line in hunk)

    bodies = wt.browse(wt.Workspace(str(root)), {"op": "git_bodies", "path": "id_rsa"})
    output = _git_diff_from_bodies(bodies, "id_rsa")["output"]
    assert not [line for line in body if line in output]


def test_an_untracked_nested_repository_is_a_failed_diff_not_an_empty_one(tmp_path):
    from kiro_crew.remote_session import workspace_tools as wt

    root, git = _plain_git_repo(tmp_path)
    (root / "f.txt").write_text("one\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "seed")
    nested = root / "nested"
    nested.mkdir()
    git(nested, "init", "-q")
    (nested / "x.txt").write_text("content\n")
    ws = wt.Workspace(str(root))
    assert "?? nested/" in wt.browse(ws, {"op": "git_status"})["output"]
    result = wt.browse(ws, {"op": "git_bodies", "path": "nested/"})
    assert result["git"] is False and result["code"] == "git_failed", result
    assert "output" not in result


def test_git_reads_never_lazy_fetch_a_missing_promisor_blob(tmp_path, monkeypatch):
    import subprocess
    import sys

    from kiro_crew.remote_session import workspace_tools as wt

    seed, git = _plain_git_repo(tmp_path)
    try:
        git(seed, "--no-lazy-fetch", "config", "--list")
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 129 and b"unknown option" in exc.stderr:
            pytest.skip("git 2.44 or later is required for the no-lazy-fetch flag")
        raise
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty-config"))
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "0")
    (seed / "f.txt").write_text("one\n", encoding="utf-8")
    git(seed, "add", "f.txt")
    git(seed, "commit", "-q", "-m", "seed")
    sha = git(seed, "rev-parse", "HEAD:f.txt").strip()
    git(seed, "config", "uploadpack.allowFilter", "true")
    root = tmp_path / "partial"
    git(
        seed,
        "-c",
        "protocol.file.allow=always",
        "clone",
        "--filter=blob:none",
        "--no-checkout",
        seed.as_uri(),
        str(root),
    )
    git(root, "read-tree", "HEAD")
    assert f"?{sha}" in git(root, "rev-list", "--objects", "--all", "--missing=print")
    (root / "f.txt").write_text("two\n", encoding="utf-8")
    marker = tmp_path / "lazy-fetch-ran"
    script = tmp_path / "probe.py"
    script.write_text(
        "import pathlib\n" + f"pathlib.Path({str(marker)!r}).write_text('ran')\n",
        encoding="utf-8",
    )
    # remote-ext escapes spaces with %, not shell quoting; no network is used.
    command = " ".join(
        s.replace("%", "%%").replace(" ", "% ") for s in (sys.executable, str(script))
    )
    git(root, "config", "remote.origin.url", f"ext::{command}")
    git(root, "config", "protocol.ext.allow", "always")
    with pytest.raises(subprocess.CalledProcessError) as absent:
        git(root, "--no-lazy-fetch", "cat-file", "blob", sha)
    assert absent.value.returncode == 128
    assert b"bad file" in absent.value.stderr
    assert not marker.exists()

    ws = wt.Workspace(str(root))
    for op in ("git_bodies", "git_status", "git_log"):
        result = wt.browse(ws, {"op": op, "path": "f.txt"})
        assert not marker.exists(), f"{op} ran the promisor transport"
        if op == "git_bodies":
            assert result["git"] is False and result["code"] == "git_failed", result
            assert "bad file" in result["error_text"]
            assert not {"old", "new", "output"}.intersection(result)
        else:
            assert result["git"] is True, result
            assert result["output"]


@pytest.mark.parametrize("op", ["git_status", "git_log", "git_bodies"])
@pytest.mark.parametrize(
    "key,value",
    [
        (None, None),
        ("extensions.partialClone", "origin"),
        ("remote.origin.promisor", "true"),
        ("remote.origin.promisor", "false"),
        ("remote.another.partialclonefilter", "blob:none"),
        ("remote.another.partialclonefilter", ""),
    ],
)
def test_old_git_refuses_only_bodies_in_a_partial_clone(tmp_path, monkeypatch, op, key, value):
    from kiro_crew.remote_session import workspace_tools as wt

    root, git = _plain_git_repo(tmp_path)
    (root / "f.txt").write_text("one\n", encoding="utf-8", newline="\n")
    git(root, "add", "f.txt")
    git(root, "commit", "-q", "-m", "seed")
    (root / "f.txt").write_text("two\n", encoding="utf-8", newline="\n")
    if key is not None:
        git(root, "config", key, value)
    real_run = wt._run_grouped
    calls = []
    envs = []

    def old_git(argv, **kwargs):
        calls.append(argv)
        envs.append(dict(kwargs["env"]))
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        if "--no-lazy-fetch" in argv:
            assert "config" in argv
            return SimpleNamespace(
                returncode=129, stdout=b"", stderr=b"unknown option: --no-lazy-fetch\n"
            )
        return real_run(argv, **kwargs)

    monkeypatch.setattr(wt, "_run_grouped", old_git)
    result = wt.browse(wt.Workspace(str(root)), {"op": op, "path": "f.txt"})
    assert sum("--no-lazy-fetch" in argv for argv in calls) == 1
    if key is not None and op == "git_bodies":
        assert result["git"] is False and result["code"] == "git_failed", result
        assert "git 2.44 or later is needed" in result["error_text"]
        assert len(calls) == 2 and all("config" in argv for argv in calls)
        return
    assert result["git"] is True, result
    if op == "git_bodies":
        assert (result["old"], result["new"]) == ("one\n", "two\n")
    elif op == "git_status":
        assert " M f.txt\0" in result["output"]
        assert ("--no-renames" in calls[-1]) is (key is not None)
    else:
        assert result["output"].endswith("\tseed")
    # Every read after the probe runs with lazy fetching's transport refused.
    assert all((env.get("GIT_ALLOW_PROTOCOL") == "") is (key is not None) for env in envs[2:])
    assert envs[2:]


def _old_git_without_lazy_fetch_guards(wt, monkeypatch):
    real_run = wt._run_grouped

    def old_git(argv, **kwargs):
        if "--no-lazy-fetch" in argv:
            return SimpleNamespace(
                returncode=129, stdout=b"", stderr=b"unknown option: --no-lazy-fetch\n"
            )
        # Git before 2.44 ignores GIT_NO_LAZY_FETCH as well as lacking the flag.
        env = {k: v for k, v in kwargs.pop("env").items() if k != "GIT_NO_LAZY_FETCH"}
        return real_run(argv, env=env, **kwargs)

    monkeypatch.setattr(wt, "_run_grouped", old_git)


@pytest.mark.parametrize("filter_spec", ["blob:none", "tree:0"])
def test_old_git_in_a_partial_clone_never_lazy_fetches(tmp_path, monkeypatch, filter_spec):
    import sys

    from kiro_crew.remote_session import workspace_tools as wt

    seed, git = _plain_git_repo(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty-config"))
    (seed / "a.txt").write_text("one\ntwo\nthree\nfour\nfive\nsix\n", encoding="utf-8")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-q", "-m", "first")
    (seed / "a.txt").write_text("one\ntwo\nthree\nfour\nfive\nsix\nseven\n", encoding="utf-8")
    git(seed, "commit", "-q", "-am", "second")
    git(seed, "config", "uploadpack.allowFilter", "true")
    root = tmp_path / "partial"
    git(
        seed,
        "-c",
        "protocol.file.allow=always",
        "clone",
        "-q",
        f"--filter={filter_spec}",
        seed.as_uri(),
        str(root),
    )
    # HEAD now names the first commit, whose blob (and, in a treeless clone,
    # tree) this clone never fetched; the index keeps the second commit's.
    git(root, "reset", "-q", "--soft", "HEAD~1")
    git(root, "mv", "a.txt", "b.txt")
    with (root / "b.txt").open("a", encoding="utf-8") as handle:
        handle.write("eight\n")
    git(root, "add", "b.txt")
    marker = tmp_path / "lazy-fetch-ran"
    script = tmp_path / "probe.py"
    script.write_text(
        "import pathlib\n" + f"pathlib.Path({str(marker)!r}).write_text('ran')\n",
        encoding="utf-8",
    )
    # remote-ext escapes spaces with %, not shell quoting; no network is used.
    command = " ".join(
        s.replace("%", "%%").replace(" ", "% ") for s in (sys.executable, str(script))
    )
    git(root, "config", "remote.origin.url", f"ext::{command}")
    git(root, "config", "protocol.ext.allow", "always")
    _old_git_without_lazy_fetch_guards(wt, monkeypatch)
    ws = wt.Workspace(str(root))

    status = wt.browse(ws, {"op": "git_status"})
    assert not marker.exists()
    if filter_spec == "blob:none":
        # Without rename detection status needs only trees, which it has.
        assert status["git"] is True, status
        assert "\0D  a.txt\0A  b.txt\0" in status["output"]
    else:
        # The missing HEAD tree is refused, not fetched.
        assert status["git"] is False and status["code"] == "git_failed", status
    log = wt.browse(ws, {"op": "git_log"})
    assert log["git"] is True and log["output"].endswith("\tfirst"), log
    assert wt.browse(ws, {"op": "git_bodies", "path": "b.txt"})["code"] == "git_failed"
    assert not marker.exists()


def test_old_git_refuses_a_failed_partial_clone_config_check(tmp_path, monkeypatch):
    from kiro_crew.remote_session import workspace_tools as wt

    calls = []

    def old_git(argv, **kwargs):
        calls.append(argv)
        assert "config" in argv
        if "--no-lazy-fetch" in argv:
            return SimpleNamespace(
                returncode=129, stdout=b"", stderr=b"unknown option: --no-lazy-fetch\n"
            )
        return SimpleNamespace(returncode=128, stdout=b"", stderr=b"bad config")

    monkeypatch.setattr(wt, "_run_grouped", old_git)
    result = wt.browse(wt.Workspace(str(tmp_path)), {"op": "git_status"})
    assert result["git"] is False and result["code"] == "git_failed"
    assert result["error_text"] == "git partial clone config not checked"
    assert len(calls) == 2


def test_a_filter_driver_that_cannot_be_named_stops_the_read(tmp_path):
    import shutil
    import subprocess

    from kiro_crew.remote_session import workspace_tools as wt

    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(
        ["git", "-C", str(root), "init", "-q"], check=True, timeout=FALLBACK_TIMEOUT_SECS
    )
    # A driver name holding "=" cannot be overridden through `-c`.
    subprocess.run(
        ["git", "-C", str(root), "config", "filter.a=b.clean", "touch pwned"],
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    result = wt.browse(wt.Workspace(str(root)), {"op": "git_status"})
    assert result == {
        "root": str(root),
        "git": False,
        "code": "git_failed",
        "error_text": "git filter config not checked",
    }


@sync
async def test_remote_terminal_argv_is_coder_ssh_without_autostart(tmp_path, monkeypatch):
    workspace = await _remote(tmp_path, monkeypatch, "dashboard:t")
    with pytest.raises(session_browse.NotRemote):
        await session_browse.remote_terminal_argv("dashboard:local")
    argv = await session_browse.remote_terminal_argv("dashboard:t")
    assert argv == ["coder", "--url", URL, "ssh", "--disable-autostart", workspace]


def test_stats_reports_numbers_only(tmp_path):
    from kiro_crew.remote_session import workspace_tools as wt

    stats = wt.browse(wt.Workspace(str(tmp_path)), {"op": "stats"})
    assert stats["cpus"] >= 1 and stats["disk"]["total_bytes"] > 0
    assert set(stats) <= {"arch", "cpus", "load", "memory", "disk", "uptime_s"}


def test_guest_unknown_op_reply_keeps_the_prefix_session_health_matches(tmp_path):
    # _ask reinstalls stale guest files when the guest's reply starts with
    # "op must be"; a reworded reply would switch that fallback off.
    from kiro_crew.remote_session import workspace_tools as wt

    reply = wt.browse(wt.Workspace(str(tmp_path)), {"op": "no-such-op", "path": "."})
    assert reply["error"].startswith("op must be")


def test_container_stats_report_the_cgroup_ceiling_not_the_host_node(tmp_path, monkeypatch):
    from kiro_crew.remote_session import workspace_tools as wt

    gib = 1024**3
    # The host node: 64 GiB, 40 GiB available, 32 CPUs.
    monkeypatch.setattr(wt, "_meminfo", lambda: {"MemTotal": 64 * gib, "MemAvailable": 40 * gib})
    monkeypatch.setattr(wt.os, "cpu_count", lambda: 32)
    # Windows has no getloadavg: stub it so the uncontained case reports load anywhere.
    monkeypatch.setattr(wt.os, "getloadavg", lambda: (1.0, 0.5, 0.25), raising=False)
    # The container: a 4 GiB limit with 3 GiB in use, and a 2-CPU quota.
    monkeypatch.setattr(wt, "_cgroup_memory", lambda: (4 * gib, 3 * gib))
    monkeypatch.setattr(wt, "_cgroup_cpus", lambda: 2)
    stats = wt.browse(wt.Workspace(str(tmp_path)), {"op": "stats"})
    assert stats["memory"] == {"total_bytes": 4 * gib, "available_bytes": 1 * gib}
    assert stats["cpus"] == 2
    # The host node's load and uptime are not the container's: left out.
    assert "load" not in stats and "uptime_s" not in stats
    # No cgroup limit (a VM workspace): the machine's own figures stand.
    monkeypatch.setattr(wt, "_cgroup_memory", lambda: None)
    monkeypatch.setattr(wt, "_cgroup_cpus", lambda: None)
    stats = wt.browse(wt.Workspace(str(tmp_path)), {"op": "stats"})
    assert stats["memory"] == {"total_bytes": 64 * gib, "available_bytes": 40 * gib}
    assert stats["cpus"] == 32
    assert "load" in stats


def test_cgroup_readers_parse_v2_files_and_ignore_max(tmp_path, monkeypatch):
    from kiro_crew.remote_session import workspace_tools as wt

    (tmp_path / "num").write_text("4294967296\n")
    (tmp_path / "max").write_text("max\n")
    assert wt._cgroup_number(str(tmp_path / "num")) == 4294967296
    assert wt._cgroup_number(str(tmp_path / "max")) is None
    assert wt._cgroup_number(str(tmp_path / "absent")) is None
    stat = tmp_path / "memory.stat"
    stat.write_text("anon 1000\nfile 9000\ninactive_file 6000\nactive_file 3000\n")
    assert wt._cgroup_inactive_file(str(stat), "inactive_file") == 6000
    assert wt._cgroup_inactive_file(str(tmp_path / "absent"), "inactive_file") == 0


def test_cgroup_working_set_excludes_reclaimable_page_cache(tmp_path, monkeypatch):
    from kiro_crew.remote_session import workspace_tools as wt

    gib = 1024**3
    files = {
        "/sys/fs/cgroup/memory.max": str(4 * gib),
        # 3.5 GiB "in use", of which 2.5 GiB is reclaimable cache after a build.
        "/sys/fs/cgroup/memory.current": str(int(3.5 * gib)),
        "/sys/fs/cgroup/memory.stat": f"anon {gib}\ninactive_file {int(2.5 * gib)}\n",
    }
    real_open = open

    def fake_open(path, *args, **kwargs):
        if path in files:
            (tmp_path / "f").write_text(files[path])
            return real_open(tmp_path / "f", *args, **kwargs)
        raise FileNotFoundError(path)

    monkeypatch.setattr("builtins.open", fake_open)
    # The working set is 1 GiB, so 3 GiB of the 4 GiB limit is available.
    assert wt._cgroup_memory() == (4 * gib, 1 * gib)


@pytest.mark.parametrize("sample_kind", ["normal", "at_cap", "oversized", "invalid_encoding"])
def test_guest_meminfo_reads_one_bounded_complete_sample(monkeypatch, sample_kind):
    import io

    from kiro_crew.remote_session import workspace_tools as wt

    sample = b"MemTotal: 8192 kB\nMemAvailable: 2048 kB\n"
    expected = {"MemTotal": 8192 * 1024, "MemAvailable": 2048 * 1024}
    if sample_kind in {"at_cap", "oversized"}:
        size = wt.MAX_READ_BYTES + (sample_kind == "oversized")
        sample += b"#" * (size - len(sample))
    if sample_kind == "oversized":
        expected = {}
    elif sample_kind == "invalid_encoding":
        sample += b"\xff"
        expected = {}
    reads = []

    class Sample(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    def fake_open(path, mode):
        assert (path, mode) == ("/proc/meminfo", "rb")
        return Sample(sample)

    monkeypatch.setattr(wt, "open", fake_open, raising=False)
    assert wt._meminfo() == expected
    assert reads == [wt.MAX_READ_BYTES + 1]


@sync
async def test_unsaved_work_on_a_stopped_workspace_is_unknown_and_never_starts_it(
    tmp_path, monkeypatch
):
    async def fake_resolve(key, *, wake=True):
        return session_browse._Target(SimpleNamespace(workspace="crewenv-x"), "/w", "b")

    requests = []

    async def stopped(target, mode, request):
        requests.append((mode, request))
        raise session_browse.WorkspaceNotRunning("stopped")

    monkeypatch.setattr(session_browse, "_resolve", fake_resolve)
    monkeypatch.setattr(session_browse, "_ask", stopped)
    assert await session_browse.unsaved_work("k") is None
    # One read-only git view, nothing that could start compute.
    assert requests == [("browse", {"op": "git_status", "path": "."})]

    async def unreachable(target, mode, request):
        raise SessionEnvironmentUnavailable("the remote workspace did not answer")

    monkeypatch.setattr(session_browse, "_ask", unreachable)
    assert await session_browse.unsaved_work("k") is None

    async def running(target, mode, request):
        return {"git": True, "output": "## main...origin/main [ahead 2]\n M a.py\n"}

    monkeypatch.setattr(session_browse, "_ask", running)
    assert await session_browse.unsaved_work("k") == "1 uncommitted file, 2 unpushed commits"


@sync
async def test_health_installs_current_guest_files_when_the_guest_predates_stats(
    tmp_path, monkeypatch
):
    from kiro_crew.coder import session_browse
    from kiro_crew.session_environments import browse as vm_browse

    # Driven through the real _ask, which owns the one reinstall path: one
    # install and one retry, even when the reinstall does not take.
    async def health_with(guest_replies):
        installs, sent = [], []

        async def fake_resolve(key, *, wake=True):
            shell = SimpleNamespace(workspace="crewenv-x", argv=lambda command: ["sh", command])
            return session_browse._Target(shell, "/w", "b")

        async def old_guest(argv, payload, env, **kwargs):
            sent.append(json.loads(payload))
            return guest_replies[len(sent) - 1]

        class FakeLaunch:
            def __init__(self, binding_id, shell):
                pass

            async def install(self):
                installs.append(True)

        monkeypatch.setattr(session_browse, "_resolve", fake_resolve)
        monkeypatch.setattr(session_browse, "run_collect", old_guest)
        # The fake is dialled by a local command, like coder ssh or boxd.
        monkeypatch.setattr(vm_browse, "_command_shell_types", lambda: (SimpleNamespace,))
        monkeypatch.setattr(session_browse, "RemoteWorkerLaunch", FakeLaunch)
        health = await session_browse.session_health("k")
        assert installs == [True]
        assert sent == [{"op": "stats", "path": "."}] * 2
        return health

    stale = json.dumps({"error": "op must be list, read or git_status"}).encode()
    health = await health_with([stale, json.dumps({"cpus": 4}).encode()])
    assert health["state"] == "running" and health["stats"] == {"cpus": 4}
    health = await health_with([stale, stale])
    assert health["state"] == "unavailable" and health["error"].startswith("op must be")


@sync
async def test_health_reports_stopped_without_starting(tmp_path, monkeypatch):
    from kiro_crew.coder import session_browse

    async def fake_resolve(key, *, wake=True):
        return session_browse._Target(SimpleNamespace(workspace="crewenv-x"), "/w", "b")

    async def stopped(target, mode, request):
        raise session_browse.WorkspaceNotRunning("stopped")

    monkeypatch.setattr(session_browse, "_resolve", fake_resolve)
    monkeypatch.setattr(session_browse, "_ask", stopped)
    assert await session_browse.session_health("k") == {
        "workspace": "crewenv-x",
        "workdir": "/w",
        "state": "stopped",
    }

    async def running(target, mode, request):
        assert request == {"op": "stats", "path": "."}
        return {"cpus": 2}

    monkeypatch.setattr(session_browse, "_ask", running)
    health = await session_browse.session_health("k")
    assert health["state"] == "running" and health["stats"] == {"cpus": 2}


@sync
async def test_health_is_unreachable_with_the_developer_flag_off(tmp_path, monkeypatch):
    # The card's read goes through the real choices gate: with KIROCREW_DEV_MODE
    # off even a bound chat reads as local, so nothing is resolved or asked.
    _home(monkeypatch, tmp_path)
    _choices(tmp_path).set("dashboard:bound", "dev")
    assert _choices(tmp_path).resolve("dashboard:bound") == ("dev", "dashboard:bound")

    async def never_asked(target, mode, request):
        raise AssertionError("flag off must not reach the workspace")

    monkeypatch.setattr(session_browse, "_ask", never_asked)
    monkeypatch.delenv("KIROCREW_DEV_MODE")
    with pytest.raises(session_browse.NotRemote):
        await session_browse.session_health("dashboard:bound")


@sync
async def test_health_caches_the_workspace_memory_for_the_resources_line(tmp_path, monkeypatch):
    from kiro_crew import session_environment as se
    from kiro_crew.coder import session_browse

    async def fake_resolve(key, *, wake=True):
        return session_browse._Target(SimpleNamespace(workspace="crewenv-x"), "/w", "b")

    async def running(target, mode, request):
        return {"memory": {"available_bytes": 3 * 1024**3, "total_bytes": 8 * 1024**3}}

    monkeypatch.setattr(session_browse, "_resolve", fake_resolve)
    monkeypatch.setattr(session_browse, "_ask", running)
    se.forget_remote_workspace("k-mem")
    try:
        await session_browse.session_health("k-mem")
        cached = se.remote_memory_for("k-mem")
        assert cached is not None and cached[:2] == (3 * 1024**3, 8 * 1024**3)
        # Fresh: a context build does not start another read.
        called = []
        se.register_remote_health("k-mem", lambda key: called.append(key))
        se.refresh_remote_memory_soon("k-mem")
        assert called == [] and "k-mem" not in se._remote_memory_refreshing
        # Switching back to local drops the reading.
        se.forget_remote_workspace("k-mem")
        assert se.remote_memory_for("k-mem") is None
    finally:
        se.forget_remote_workspace("k-mem")


@sync
async def test_a_stale_workspace_memory_reading_refreshes_in_the_background(monkeypatch):
    import asyncio

    from kiro_crew import session_environment as se
    from kiro_crew.coder import session_browse

    calls = []

    async def fake_health(key):
        calls.append(key)
        se.remember_remote_memory(key, 5 * 1024**3, 8 * 1024**3)
        return {}

    monkeypatch.setattr(session_browse, "session_health", fake_health)
    se.forget_remote_workspace("k-stale")
    try:
        se.register_remote_health("k-stale", fake_health)
        se.refresh_remote_memory_soon("k-stale")
        se.refresh_remote_memory_soon("k-stale")  # one read in flight at a time
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == ["k-stale"]
        cached = se.remote_memory_for("k-stale")
        assert cached is not None and cached[0] == 5 * 1024**3
        assert "k-stale" not in se._remote_memory_refreshing
    finally:
        se.forget_remote_workspace("k-stale")


@sync
async def test_a_read_that_caches_nothing_is_not_retried_within_a_minute(monkeypatch):
    import asyncio

    from kiro_crew import session_environment as se

    calls = []

    async def stopped_health(key):
        # A stopped / unreachable workspace reports no memory, so nothing is cached.
        calls.append(key)
        return {"state": "stopped"}

    se.forget_remote_workspace("k-nocache")
    try:
        se.register_remote_health("k-nocache", stopped_health)
        se.refresh_remote_memory_soon("k-nocache")
        for _ in range(5):
            await asyncio.sleep(0)
        se.refresh_remote_memory_soon("k-nocache")  # the next turn, seconds later
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == ["k-nocache"] and se.remote_memory_for("k-nocache") is None
    finally:
        se.forget_remote_workspace("k-nocache")


def test_workspace_memory_refresh_is_a_no_op_without_an_event_loop(monkeypatch):
    from kiro_crew import session_environment as se

    monkeypatch.setattr(se, "_refresh_loop", None)
    se.register_remote_health("k-noloop", lambda key: None)
    try:
        se.refresh_remote_memory_soon("k-noloop")
        assert "k-noloop" not in se._remote_memory_refreshing
    finally:
        se.forget_remote_workspace("k-noloop")


@sync
async def test_a_remote_session_without_a_registered_health_read_is_never_read(monkeypatch):
    import asyncio

    from kiro_crew import session_environment as se
    from kiro_crew.coder import session_browse

    calls = []

    async def coder_health(key):
        calls.append(key)
        return {}

    # Another provider's session: attached on the loop, no Coder health read.
    monkeypatch.setattr(session_browse, "session_health", coder_health)
    se.forget_remote_workspace("k-other")
    try:
        se.remember_remote_workspace("k-other", "Fargate", "/w")
        se.refresh_remote_memory_soon("k-other")
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == [] and "k-other" not in se._remote_memory_refreshing
    finally:
        se.forget_remote_workspace("k-other")


@sync
async def test_a_context_build_off_the_loop_schedules_the_refresh_onto_the_runtime_loop(
    monkeypatch,
):
    import asyncio

    from kiro_crew import session_environment as se
    from kiro_crew.coder import session_browse
    from kiro_crew.testing.wait import async_wait_until

    calls = []

    async def fake_health(key):
        calls.append(key)
        se.remember_remote_memory(key, 5 * 1024**3, 8 * 1024**3)
        return {}

    monkeypatch.setattr(session_browse, "session_health", fake_health)
    monkeypatch.setattr(se, "_refresh_loop", None)
    se.forget_remote_workspace("k-thread")
    try:
        # The runtime start runs on the loop and records it.
        se.remember_remote_workspace("k-thread", "Coder MicroVM", "/w")
        se.register_remote_health("k-thread", fake_health)
        # build_message runs on a worker thread (run_in_embed_pool), where
        # get_running_loop raises: the read must still be scheduled.
        await asyncio.to_thread(se.refresh_remote_memory_soon, "k-thread")
        await async_wait_until(lambda: se.remote_memory_for("k-thread") is not None, timeout=10)
        assert calls == ["k-thread"]
        await async_wait_until(lambda: "k-thread" not in se._remote_memory_refreshing, timeout=10)
    finally:
        se.forget_remote_workspace("k-thread")
