"""An ACP harness start the launcher refused over a config save starts once more.

A ``config.json`` save by another process (``kirocrew config set`` in a terminal) that
lands between a spawn's pre-spawn pass and the Linux launcher's pin refuses the spawn
before the harness runs. ``sandbox.launcher_refusal`` reads that line as ``transient``,
so neither ACP transport reports it as a sandbox that cannot initialize: the per-session
client takes its one start retry and the shared runtime one more start, each with a fresh
pass and pin. A second refusal is the start's answer. A name a link holds now is still a
sandbox refusal: the launcher follows the link and prints the same line, so the verdict
also asks that the name holds a regular file. A temporary session, which keeps no stderr
ring, takes the same retry; a remote-workspace handle, whose relay the failed start
closed, takes neither this retry nor the stale-spec one.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from test_acp_sandbox_init_classification import _client, _counting_spawn, _dies
from test_cron_run_after_config_save import (  # noqa: F401 -- _home is a fixture
    _foreign_save,
    _home,
    _link_to_a_copy,
    _pin_refusal,
)

from kiro_crew import agent as agent_mod
from kiro_crew import sandbox
from kiro_crew.acp import skill_projection
from kiro_crew.acp.client import AcpError, AcpSandboxInitFailed, is_sandbox_init_failure_output
from kiro_crew.acp.harness.base import SpawnPlan
from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeError
from kiro_crew.testing import fake_acp_backend

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux namespace launcher only")


@pytest.fixture
def crew_home(request: pytest.FixtureRequest) -> Path:
    """The data home ``_home`` makes, with ``config.json`` in it."""
    return request.getfixturevalue("_home")


def test_the_pins_refusal_of_a_foreign_save_is_transient(tmp_path: Path, crew_home: Path) -> None:
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _foreign_save)
    assert sandbox.launcher_refusal(reason) == ("transient", reason, "")
    assert is_sandbox_init_failure_output(reason) is False


def test_a_link_at_the_name_is_still_a_sandbox_refusal(tmp_path: Path, crew_home: Path) -> None:
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _link_to_a_copy)
    assert sandbox.launcher_refusal(reason) == ("no_backend", reason, "")
    assert is_sandbox_init_failure_output(reason) is True


def test_another_names_refusal_is_still_a_sandbox_refusal(tmp_path: Path, crew_home: Path) -> None:
    other = crew_home / "denied_commands.json"
    other.write_text("{}", encoding="utf-8")
    reason = _pin_refusal(tmp_path, other, _foreign_save)
    assert sandbox.launcher_refusal(reason) == ("no_backend", reason, "")


@pytest.mark.asyncio
async def test_a_client_start_refused_by_a_config_save_starts_once_more(
    tmp_path: Path, crew_home: Path
) -> None:
    """One more start, with a fresh pass and pin; a second refusal is the start's answer."""
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _foreign_save)
    client = _client([reason], crew_wrap=True)
    attempts: list[int] = []
    client._spawn = _counting_spawn(client, attempts)
    client._initialize_session = _dies

    with patch("kiro_crew.acp.client.corroborate_launcher_refusal", return_value=None):
        with pytest.raises(AcpError) as caught:
            await client.ensure_ready()

    assert not isinstance(caught.value, AcpSandboxInitFailed)
    assert len(attempts) == 2


def _runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: list[list[str]],
    memory_mode: str = "persistent",
) -> tuple[AcpRuntime, list[int]]:
    """An ``AcpRuntime`` whose starts run *first*'s commands in turn, then the fake backend.

    Returns it with the list its plan appends one entry to per start.
    """
    rt = AcpRuntime(
        work_dir=tmp_path / "wd", agent="kirocrew", sandbox_mode="off", memory_mode=memory_mode
    )
    rt._KILL_TERM_TIMEOUT = 1.0
    rt._KILL_REAP_TIMEOUT = 1.0
    starts: list[int] = []

    async def _plan() -> SpawnPlan:
        starts.append(1)
        if len(starts) <= len(first):
            return SpawnPlan(argv=first[len(starts) - 1])
        return SpawnPlan(
            argv=[sys.executable, fake_acp_backend.__file__, "acp", "--agent", "kirocrew"]
        )

    monkeypatch.setattr(rt, "_resolve_spawn_plan", _plan)
    monkeypatch.setattr(
        skill_projection, "prepare_native_skill_projection", lambda _wd, **_kw: None
    )
    return rt, starts


def _exits_on(line: str) -> list[str]:
    """A child that prints *line* to stderr and exits 1, as the launcher does when it refuses."""
    return [sys.executable, "-c", f"import sys; sys.exit({line!r})"]


async def _teardown(rt: AcpRuntime) -> None:
    if rt._process is not None:
        await rt.kill(expected=True, reason="test teardown")


@pytest.mark.asyncio
async def test_a_runtime_start_refused_by_a_config_save_starts_once_more(
    tmp_path: Path, crew_home: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _foreign_save)
    rt, starts = _runtime(tmp_path, _floor_monkeypatch, [_exits_on(reason)])
    try:
        await rt.spawn()
        assert len(starts) == 2
        assert rt.is_alive()
    finally:
        await _teardown(rt)


@pytest.mark.asyncio
async def test_a_runtime_start_refused_twice_is_refused(
    tmp_path: Path, crew_home: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _foreign_save)
    rt, starts = _runtime(tmp_path, _floor_monkeypatch, [_exits_on(reason)] * 2)
    try:
        with pytest.raises(AcpRuntimeError):
            await rt.spawn()
        assert len(starts) == 2
    finally:
        await _teardown(rt)


@pytest.mark.asyncio
async def test_a_runtime_start_refused_for_another_reason_is_not_retried(
    tmp_path: Path, crew_home: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _link_to_a_copy)
    rt, starts = _runtime(tmp_path, _floor_monkeypatch, [_exits_on(reason)])
    try:
        with pytest.raises(AcpRuntimeError):
            await rt.spawn()
        assert len(starts) == 1
    finally:
        await _teardown(rt)


@pytest.mark.asyncio
async def test_a_temporary_runtime_start_refused_by_a_config_save_starts_once_more(
    tmp_path: Path, crew_home: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    # A temporary session keeps no stderr ring; the drain's latch still sees the line.
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _foreign_save)
    rt, starts = _runtime(
        tmp_path, _floor_monkeypatch, [_exits_on(reason)], memory_mode="temporary"
    )
    try:
        await rt.spawn()
        assert len(starts) == 2
        assert rt.is_alive()
    finally:
        await _teardown(rt)


@pytest.mark.asyncio
async def test_a_remote_workspace_runtime_start_refused_by_a_config_save_is_not_retried(
    tmp_path: Path, crew_home: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    # The failed start's kill closes the relay, so a second start would serve no workspace.
    reason = _pin_refusal(tmp_path, crew_home / "config.json", _foreign_save)
    rt, starts = _runtime(tmp_path, _floor_monkeypatch, [_exits_on(reason)])
    closed: list[int] = []

    async def _close() -> None:
        closed.append(1)

    rt._remote_workspace = {"server": {"name": "workspace"}, "workdir": "/w", "close": _close}
    try:
        with pytest.raises(AcpRuntimeError):
            await rt.spawn()
        assert len(starts) == 1
        assert closed
    finally:
        await _teardown(rt)


@pytest.mark.asyncio
async def test_a_remote_workspace_runtime_start_with_a_stale_spec_is_not_retried(
    tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, starts = _runtime(tmp_path, _floor_monkeypatch, [])
    closed: list[int] = []

    async def _close() -> None:
        closed.append(1)

    def _stale(_snapshot: object) -> None:
        raise agent_mod.DerivedSpecStale("default spec changed during load")

    _floor_monkeypatch.setattr(agent_mod, "require_unchanged_derived_spec", _stale)
    rt._remote_workspace = {"server": {"name": "workspace"}, "workdir": "/w", "close": _close}
    try:
        with pytest.raises(AcpRuntimeError) as caught:
            await rt.spawn()
        assert isinstance(caught.value.__cause__, agent_mod.DerivedSpecStale)
        assert len(starts) == 1
        assert closed
    finally:
        await _teardown(rt)


def test_a_revive_clears_the_launcher_latch(tmp_path: Path) -> None:
    rt = AcpRuntime(work_dir=tmp_path / "wd", agent="kirocrew", sandbox_mode="off")
    rt._launcher_transient_refusal = "sandbox: FATAL -- the launcher did not publish"
    rt._mark_dead("killed (failed init handshake cleanup)")
    rt._process_tree_confirmed_dead = True

    assert asyncio.run(rt._revive_after_failed_start()) is True
    assert rt._launcher_transient_refusal == ""
