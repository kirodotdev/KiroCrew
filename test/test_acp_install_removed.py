"""An agent start on a gateway whose install an update removed is named, not a bare file error.

Builder Toolbox and other install managers keep each version in its own folder
and delete the old one after an update, while a gateway started from it keeps
running. Every agent start runs that gateway's own interpreter first, so each
start then fails with ``[Errno 2] No such file or directory`` naming it. After
the spawn's one retry, both start paths raise ``AcpInstallRemoved``. Its one
sentence says to restart Kiro Crew when a restart from this gateway can run
(the restart's own target resolution), and to quit and open it again when none
can. Every other spawn error is unchanged.
"""

from __future__ import annotations

import asyncio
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
from kiro_crew.testing.wait import await_until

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


def _restart(can_run: bool):
    """Answer the restart's own resolution, as ``POST /api/restart`` would."""
    return patch(
        "kiro_crew.dashboard.handlers.updates_apply.restart_can_run",
        AsyncMock(return_value=can_run),
    )


_REMOVED = "The files Kiro Crew is running from were removed."
_RESTART_SENTENCE = f"{_REMOVED} Restart Kiro Crew, then send your message again."
_QUIT_SENTENCE = f"{_REMOVED} Quit Kiro Crew and open it again, then send your message again."


@pytest.mark.asyncio
@pytest.mark.parametrize("can_run, sentence", [(True, _RESTART_SENTENCE), (False, _QUIT_SENTENCE)])
async def test_the_runtime_start_names_the_removed_interpreter_after_the_retry(
    no_backoff, removed_interpreter, can_run, sentence
):
    missing = _enoent(removed_interpreter)
    factory, calls = _factory(missing, missing)
    with _restart(can_run), pytest.raises(AcpInstallRemoved) as raised:
        await runtime_mod._retrying_spawn_factory(factory)
    assert len(calls) == 2  # the runtime's one retry still runs first
    assert raised.value.executable == removed_interpreter
    assert raised.value.transient is False
    assert raised.value.__cause__ is missing
    assert raised.value.restart_available is can_run
    # One sentence that says what to do: no path, no cause, no command.
    assert str(raised.value) == sentence


@pytest.mark.asyncio
async def test_a_restart_target_that_cannot_be_resolved_reads_as_none(
    no_backoff, removed_interpreter
):
    missing = _enoent(removed_interpreter)
    factory, _calls = _factory(missing, missing)
    broken = patch(
        "kiro_crew.dashboard.handlers.updates_apply.restart_can_run",
        AsyncMock(side_effect=RuntimeError("boom")),
    )
    with broken, pytest.raises(AcpInstallRemoved) as raised:
        await runtime_mod._retrying_spawn_factory(factory)
    assert raised.value.restart_available is False
    assert str(raised.value) == _QUIT_SENTENCE


@pytest.mark.asyncio
async def test_a_probe_that_hangs_does_not_hold_the_refusal(
    no_backoff, removed_interpreter, monkeypatch
):
    """A stalled mount must not keep the chat from its card: the probe is bounded."""
    import kiro_crew.acp.install_removed as ir

    # A zero bound expires on the probe's first await, so the hang never
    # races a wall-clock timer.
    monkeypatch.setattr(ir, "_RESTART_PROBE_TIMEOUT_S", 0)
    never = asyncio.Event()

    async def hang():
        await never.wait()
        return True

    missing = _enoent(removed_interpreter)
    factory, _calls = _factory(missing, missing)
    hung = patch("kiro_crew.dashboard.handlers.updates_apply.restart_can_run", hang)
    with hung, pytest.raises(AcpInstallRemoved) as raised:
        start = asyncio.ensure_future(runtime_mod._retrying_spawn_factory(factory))
        await await_until(start, what="the start refusing on a hung probe")
    assert raised.value.restart_available is False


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


@pytest.mark.parametrize("can_run, flag", [(True, 1), (False, 0)])
def test_the_card_carries_the_token_and_whether_a_restart_can_run(
    removed_interpreter, can_run, flag
):
    meta = _terminal_error_meta(AcpInstallRemoved(removed_interpreter, can_restart=can_run))
    assert meta == {"notice": "install_removed", "notice_args": {"restart": flag}}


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
    with _restart(True):
        error, spawns = await _start_direct(backend, tmp_path, _enoent(removed_interpreter))
    assert spawns == 2  # the client's one retry still runs first
    assert isinstance(error, AcpInstallRemoved)
    assert error.executable == removed_interpreter
    assert _terminal_error_meta(error) == {
        "notice": "install_removed",
        "notice_args": {"restart": 1},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "launcher, respawn_present, expected",
    [
        ("/opt/shim/kirocrew", False, True),  # an edition launcher runs the installed version
        (None, True, True),  # the interpreter a restart would exec is on disk
        (None, False, False),  # nothing to exec: only quit and open again is left
    ],
    ids=["launcher", "interpreter-present", "nothing"],
)
async def test_restart_can_run_asks_the_restarts_own_resolution(
    tmp_path, launcher, respawn_present, expected
):
    from kiro_crew.dashboard.handlers import updates_apply

    respawn = tmp_path / "python3.12"
    if respawn_present:
        respawn.write_text("")
        respawn.chmod(0o755)
    cleared = []
    with (
        patch.object(updates_apply, "resolve_restart_launcher", return_value=launcher),
        patch("kiro_crew.platform.wheel_engine.respawn_executable", return_value=str(respawn)),
        patch.object(
            updates_apply.update_ownership,
            "clear_restart_deferral",
            side_effect=lambda: cleared.append(True),
        ),
    ):
        assert await updates_apply.restart_can_run() is expected
    assert cleared == [], "a probe leaves a deferred restart in place"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE])
async def test_the_direct_client_keeps_a_missing_agent_binary_unchanged(
    backend, tmp_path, removed_interpreter
):
    missing = _enoent(_AGENT)
    error, spawns = await _start_direct(backend, tmp_path, missing)
    assert spawns == 2
    assert error is missing
