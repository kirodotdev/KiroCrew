"""An agent start on a gateway whose install an update removed is named, not a bare file error.

Builder Toolbox and other install managers keep each version in its own folder
and delete the old one after an update, while a gateway started from it keeps
running. Every agent start runs that gateway's own interpreter first, so each
start then fails with ``[Errno 2] No such file or directory`` naming it. After
the spawn's one retry, both start paths raise ``AcpInstallRemoved``, and the chat
card names the missing interpreter and the restart that starts the new version.
Every other spawn error is unchanged.
"""

from __future__ import annotations

import functools
import sys
from unittest.mock import AsyncMock, patch

import pytest

import kiro_crew.acp.runtime as runtime_mod
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness.base import SpawnPlan
from kiro_crew.acp.install_removed import AcpInstallRemoved, is_own_install_removed
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE
from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

_AGENT = "/opt/agent/bin/agent"


def _enoent(filename: str | None) -> FileNotFoundError:
    """A FileNotFoundError shaped like the one a spawn raises."""
    exc = FileNotFoundError(2, "No such file or directory")
    exc.filename = filename
    return exc


@pytest.fixture
def removed_interpreter(tmp_path, monkeypatch) -> str:
    """This process's interpreter as a path an update has already removed."""
    gone = str(tmp_path / "0.14.1.1" / "bin" / "python3.12")
    monkeypatch.setattr(sys, "executable", gone)
    return gone


@pytest.fixture
def present_interpreter(tmp_path, monkeypatch) -> str:
    """This process's interpreter as a path that is still on disk."""
    present = tmp_path / "bin" / "python3.12"
    present.parent.mkdir()
    present.write_text("")
    monkeypatch.setattr(sys, "executable", str(present))
    return str(present)


def test_the_removed_interpreter_named_by_the_error_is_a_removed_install(removed_interpreter):
    assert is_own_install_removed(_enoent(removed_interpreter))


def test_an_error_naming_no_file_is_judged_by_the_interpreter_being_gone(removed_interpreter):
    assert is_own_install_removed(_enoent(None))


def test_a_missing_agent_binary_is_not_a_removed_install(removed_interpreter):
    assert not is_own_install_removed(_enoent(_AGENT))


def test_an_interpreter_still_on_disk_is_not_a_removed_install(present_interpreter):
    assert not is_own_install_removed(_enoent(present_interpreter))
    assert not is_own_install_removed(_enoent(None))


def test_another_error_is_not_a_removed_install(removed_interpreter):
    assert not is_own_install_removed(PermissionError(13, "Permission denied", removed_interpreter))
    assert not is_own_install_removed(ValueError(removed_interpreter))


def _factory(*errors: BaseException):
    calls: list[tuple] = []

    async def create(*argv, **kwargs):
        calls.append(argv)
        raise errors[min(len(calls), len(errors)) - 1]

    return functools.partial(create, _AGENT, "acp"), calls


@pytest.fixture
def no_backoff(monkeypatch):
    # Through the facade: the backoff constant is bound by more than one module
    # of the runtime family, and the facade's patch reaches every holder.
    monkeypatch.setattr(runtime_mod, "_ACP_RUNTIME_RESPAWN_BACKOFF_S", 0)


@pytest.mark.asyncio
async def test_the_runtime_start_names_the_removed_interpreter_after_the_retry(
    no_backoff, removed_interpreter
):
    missing = _enoent(removed_interpreter)
    factory, calls = _factory(missing, missing)
    with pytest.raises(AcpInstallRemoved) as raised:
        await runtime_mod._retrying_spawn_factory(factory)
    assert len(calls) == 2  # the runtime's one retry still runs first
    assert raised.value.executable == removed_interpreter
    assert raised.value.transient is False
    assert raised.value.__cause__ is missing
    assert removed_interpreter in str(raised.value)
    assert "kirocrew restart" in str(raised.value)


@pytest.mark.asyncio
async def test_a_missing_agent_binary_keeps_the_runtime_error_unchanged(
    no_backoff, removed_interpreter
):
    missing = _enoent(_AGENT)
    factory, calls = _factory(missing, missing)
    with pytest.raises(FileNotFoundError) as raised:
        await runtime_mod._retrying_spawn_factory(factory)
    assert len(calls) == 2
    assert raised.value is missing


def test_the_card_carries_the_token_and_the_path(removed_interpreter):
    meta = _terminal_error_meta(AcpInstallRemoved(removed_interpreter))
    assert meta == {"notice": "install_removed", "notice_args": {"path": removed_interpreter}}


class _Adapter:
    async def resolve_spawn(self, ctx):
        return SpawnPlan(argv=[_AGENT, "--acp"], spawn_label="agent")

    async def prepare_spawn_env(self, env, *, to_thread):
        return None


async def _unwrapped(argv, **kwargs):
    return list(argv), None


async def _start_direct(backend: str, tmp_path, error: OSError) -> tuple[BaseException, int]:
    client = AcpClient(work_dir=tmp_path, acp_backend=backend)
    # Hermetic: the real one materializes the agent spec, which probes kiro-cli.
    client._prepare_spawn_workspace = lambda: None
    client._cleanup_failed_live_spawn = AsyncMock()
    # The real launch tail runs; only process creation fails, as the spawn would.
    create = AsyncMock(side_effect=error)
    with (
        patch("kiro_crew.acp.client.process_adapter_for", return_value=_Adapter()),
        patch("kiro_crew.acp.client.create_subprocess_limited", create),
        patch("kiro_crew.acp.client.wrap_argv_async", _unwrapped),
        patch("kiro_crew.acp.client._ACP_RESPAWN_BACKOFF_S", 0),
        patch("kiro_crew.acp.client.assert_voice_runtime_outside_agent_workspace"),
    ):
        with pytest.raises(Exception) as raised:
            await client.ensure_ready()
    return raised.value, create.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE])
async def test_the_direct_client_start_names_the_removed_interpreter(
    backend, tmp_path, removed_interpreter
):
    error, spawns = await _start_direct(backend, tmp_path, _enoent(removed_interpreter))
    assert spawns == 2  # the client's one retry still runs first
    assert isinstance(error, AcpInstallRemoved)
    assert error.executable == removed_interpreter
    assert _terminal_error_meta(error) == {
        "notice": "install_removed",
        "notice_args": {"path": removed_interpreter},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE])
async def test_the_direct_client_keeps_a_missing_agent_binary_unchanged(
    backend, tmp_path, removed_interpreter
):
    missing = _enoent(_AGENT)
    error, spawns = await _start_direct(backend, tmp_path, missing)
    assert spawns == 2
    assert error is missing
