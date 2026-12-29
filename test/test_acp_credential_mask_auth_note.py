"""A masked harness's startup auth failure names the credential mask.

An enforced adapter that re-exposes ``~/.aws/config`` runs with the rest of
``~/.aws`` hidden on purpose, along with every other credential store on the
read-gate floor. When such a child fails ``initialize``, ``session/new`` or its
first turn because the AWS SDK could not load a credential, the surfaced error
says so once and names the stores the mask hid, so the deliberate layout is not
reported as a broken control.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.client import AcpAuthRequired, AcpError
from kiro_crew.acp.runtime import AcpRuntimeDead, AcpRuntimeError
from kiro_crew.acp.runtime_reader_loop import _runtime_rpc_exception
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.transport_errors import _raise_acp_error
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO, ACP_BACKEND_OPENCODE
from kiro_crew.agent_sdk import host_auth
from kiro_crew.agent_sdk.tool_gate import adapter_hidden_credential_dirs
from kiro_crew.providers import acp_runtime_start
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.acp_runtime_start import _with_credential_mask_note
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_AUTH_RPC_ERROR = "RPC error: {'code': -32000, 'message': 'Authentication required'}"
_AWS_STDERR = "ERROR codex: failed to load AWS credentials"
_CODEX_SIGNED_OUT = host_auth.signed_out_message(ACP_BACKEND_CODEX)


def _auth_refusal() -> AcpRuntimeError:
    """The error a real refused request raises: the raw text, with its frame attached."""
    return _runtime_rpc_exception({"code": -32000, "message": "Authentication required"})


def _home(*leaf: str) -> str:
    return os.path.join(os.path.expanduser("~"), *leaf)


def _aws_mask() -> tuple[str, ...]:
    return (_home(".aws"),)


def _note(backend: str = ACP_BACKEND_CODEX, hidden: tuple[str, ...] | None = None) -> str:
    mask = _aws_mask() if hidden is None else hidden
    return acp_runtime_start.credential_mask_auth_note(backend, mask)


# Shaped like the codex mask: the AWS store, a sign-in cookie store, the SSH key
# store, and a deeper leaf of Kiro Crew's own data home.
_COOKIE_MASK = (_home(".aws"), _home(".midway"), _home(".ssh"), _home(".kiro", "crew", ".env"))


def _runtime(
    *,
    backend: str = ACP_BACKEND_CODEX,
    hidden: tuple[str, ...] | None = None,
    stderr: str = "",
    spawn_exc: BaseException | None = None,
    session_exc: BaseException | None = None,
    signed_out: bool = False,
) -> MagicMock:
    runtime = MagicMock()
    runtime.pid = UNALLOCATABLE_PID
    runtime.acp_backend = backend
    runtime.sandbox_hidden_dirs = _aws_mask() if hidden is None else hidden
    runtime.redacted_stderr_tail = MagicMock(return_value=stderr)
    runtime.spawn = AsyncMock(side_effect=spawn_exc)
    runtime.saw_not_logged_in = MagicMock(return_value=signed_out)
    runtime.saw_sandbox_init_failure = MagicMock(return_value=False)
    runtime.saw_delegate_launch_failure = MagicMock(return_value=False)
    runtime.kas_extract_broken_message = MagicMock(return_value="")
    runtime.settle_stderr = AsyncMock()
    runtime.kill = AsyncMock()
    handle = MagicMock(session_id="codex-sess-1", set_model=AsyncMock())
    runtime.create_session = AsyncMock(return_value=handle, side_effect=session_exc)
    return runtime


def _provider(backend: str = ACP_BACKEND_CODEX) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=backend)
    client = MagicMock()
    client.backend = backend
    client._work_dir = "/tmp/ws"
    client._agent = "kirocrew"
    client._sandbox_mode = "auto"
    client._extra_env = {}
    client._mcp_gateway_overlay = None
    client._mcp_gateway_socket = None
    client._resume_session_id = ""
    client._model = "auto"
    provider._client = client
    return provider


async def _start_error(runtime: MagicMock, backend: str = ACP_BACKEND_CODEX) -> BaseException:
    provider = _provider(backend)
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", return_value=runtime),
        patch("kiro_crew.metrics.provider.get_recorder", return_value=MagicMock()),
    ):
        with pytest.raises((AcpRuntimeError, AcpAuthRequired)) as caught:
            await provider._start_kiro_runtime()
    return caught.value


@pytest.mark.asyncio
async def test_an_auth_answer_at_initialize_names_the_mask_once():
    error = await _start_error(_runtime(stderr=_AWS_STDERR, spawn_exc=_auth_refusal()))
    assert isinstance(error, AcpAuthRequired)
    text = str(error)
    assert text.startswith(_CODEX_SIGNED_OUT)
    assert text.count(_note()) == 1


@pytest.mark.asyncio
async def test_an_auth_answer_at_session_new_names_the_mask_once():
    error = await _start_error(_runtime(stderr=_AWS_STDERR, session_exc=_auth_refusal()))
    assert isinstance(error, AcpAuthRequired)
    assert str(error).count(_note()) == 1


@pytest.mark.asyncio
async def test_an_auth_answer_at_the_respawn_after_a_dead_runtime_names_the_mask_once():
    dead = _runtime()
    dead.is_alive = MagicMock(return_value=False)
    respawned = _runtime(stderr=_AWS_STDERR, spawn_exc=_auth_refusal())
    runtimes = iter([dead, respawned])
    provider = _provider()
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", side_effect=lambda **kw: next(runtimes)),
        patch("kiro_crew.metrics.provider.get_recorder", return_value=MagicMock()),
    ):
        with pytest.raises(AcpAuthRequired) as caught:
            await provider._start_kiro_runtime()
    respawned.spawn.assert_awaited_once()
    assert str(caught.value).count(_note()) == 1


@pytest.mark.asyncio
async def test_the_stderr_signature_names_the_mask_on_the_signed_out_path():
    runtime = _runtime(
        spawn_exc=AcpRuntimeError("process exited"),
        stderr=_AWS_STDERR,
        signed_out=True,
    )
    error = await _start_error(runtime)
    assert isinstance(error, AcpAuthRequired)
    text = str(error)
    assert text.startswith(host_auth.signed_out_message(ACP_BACKEND_CODEX))
    assert text.count(_note()) == 1


@pytest.mark.asyncio
async def test_an_unmasked_spawn_gets_no_note():
    runtime = _runtime(hidden=(), stderr=_AWS_STDERR, spawn_exc=_auth_refusal())
    error = await _start_error(runtime)
    assert str(error) == _CODEX_SIGNED_OUT


@pytest.mark.asyncio
async def test_a_failure_that_is_not_an_auth_answer_gets_no_note():
    error = await _start_error(_runtime(spawn_exc=AcpRuntimeError("connection reset")))
    assert str(error) == "connection reset"


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["spawn_exc", "session_exc"])
async def test_a_signed_out_codex_shows_its_sign_in_and_no_note(failing: str):
    # Nothing on stderr: the JSON-RPC answer alone says codex is signed out. An AWS
    # credential that does not load draws the same answer, so the text names both.
    error = await _start_error(_runtime(**{failing: _auth_refusal()}))
    assert isinstance(error, AcpAuthRequired)
    assert str(error) == _CODEX_SIGNED_OUT
    assert "Codex is not signed in" in str(error) and "AWS credentials" in str(error)
    # The first message waits in this chat's queue: a new chat would never run it, and
    # sending it again would run it twice.
    assert "then resume this chat." in str(error)
    assert "new chat" not in str(error) and "send your message" not in str(error)
    assert error.backend == ACP_BACKEND_CODEX and error.auth_required is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        AcpRuntimeDead("process exited: npm: authentication required"),
        _runtime_rpc_exception(
            {
                "code": -32603,
                "message": "Internal error",
                "data": "407 Proxy Authentication Required",
            }
        ),
    ],
    ids=["process-death", "proxy-407"],
)
async def test_other_text_that_says_authentication_required_is_not_a_sign_out(exc):
    error = await _start_error(_runtime(session_exc=exc))
    assert error is exc


@pytest.mark.asyncio
async def test_a_harness_without_the_config_exposure_gets_no_note():
    runtime = _runtime(
        backend=ACP_BACKEND_OPENCODE,
        stderr=_AWS_STDERR,
        spawn_exc=_auth_refusal(),
    )
    error = await _start_error(runtime, ACP_BACKEND_OPENCODE)
    assert str(error) == _AUTH_RPC_ERROR


@pytest.mark.asyncio
async def test_a_startup_auth_failure_names_every_top_level_store_the_mask_hides():
    runtime = _runtime(hidden=_COOKIE_MASK, stderr=_AWS_STDERR, spawn_exc=_auth_refusal())
    text = str(await _start_error(runtime))
    for store in ("~/.midway", "~/.ssh", "~/.aws,"):
        assert store in text
    assert ".kiro" not in text
    assert text.count(_note(hidden=_COOKIE_MASK)) == 1


def test_the_note_for_the_real_codex_mask_names_the_cookie_and_key_stores():
    hidden = adapter_hidden_credential_dirs(ACP_BACKEND_CODEX)
    runtime = _runtime(hidden=hidden, stderr=_AWS_STDERR)
    cause = _auth_refusal()
    text = _with_credential_mask_note(runtime, _AUTH_RPC_ERROR, cause)
    for store in (".aws", ".midway", ".ssh", ".gnupg"):
        assert _home(store) in hidden
        assert f"~/{store}" in text


def test_the_note_is_never_added_twice():
    runtime = _runtime(stderr=_AWS_STDERR)
    cause = _auth_refusal()
    once = _with_credential_mask_note(runtime, _AUTH_RPC_ERROR, cause)
    twice = _with_credential_mask_note(runtime, once, cause)
    assert twice == once
    assert twice.count(_note()) == 1


def _kiro_runtimes(path: str, *, signed_out: bool) -> list[MagicMock]:
    exc = _auth_refusal()
    if path == "initialize":
        return [_runtime(backend=ACP_BACKEND_KIRO, spawn_exc=exc, signed_out=signed_out)]
    if path == "session_new":
        return [_runtime(backend=ACP_BACKEND_KIRO, session_exc=exc, signed_out=signed_out)]
    dead = _runtime(backend=ACP_BACKEND_KIRO)
    dead.is_alive = MagicMock(return_value=False)
    respawned = _runtime(backend=ACP_BACKEND_KIRO, spawn_exc=exc, signed_out=signed_out)
    return [dead, respawned]


@pytest.mark.asyncio
@pytest.mark.parametrize("signed_out", [False, True])
@pytest.mark.parametrize("path", ["initialize", "session_new", "respawn"])
async def test_the_kiro_start_path_never_calls_the_mask_helpers(path: str, signed_out: bool):
    # harness-parity H13: kiro compares the backend against the table and stops.
    runtimes = iter(_kiro_runtimes(path, signed_out=signed_out))
    provider = _provider(ACP_BACKEND_KIRO)
    with (
        patch("kiro_crew.providers.acp.AcpRuntime", side_effect=lambda **kw: next(runtimes)),
        patch("kiro_crew.metrics.provider.get_recorder", return_value=MagicMock()),
        patch("kiro_crew.providers.acp_runtime_start._with_credential_mask_note") as note_helper,
        patch("kiro_crew.providers.acp_runtime_start._name_credential_mask") as name_helper,
    ):
        with pytest.raises((AcpAuthRequired, AcpRuntimeError)) as caught:
            await provider._start_kiro_runtime()
    note_helper.assert_not_called()
    name_helper.assert_not_called()
    expected = host_auth.signed_out_message(ACP_BACKEND_KIRO) if signed_out else _AUTH_RPC_ERROR
    assert str(caught.value) == expected


# The frame codex-acp 1.11.0 ends a turn with when Bedrock cannot load a credential
# after session/new succeeded (test/fixtures/acp_frames/README.md, codex row).
_TURN_AWS_FRAME = {
    "code": -32603,
    "message": "Internal error",
    "data": "stream disconnected before completion: failed to load AWS credentials: "
    "the credentials provider was not properly configured",
}
_TURN_OTHER_FRAME = {"code": -32603, "message": "Internal error", "data": "model overloaded"}


def _turn_provider(
    frame: dict,
    *,
    backend: str = ACP_BACKEND_CODEX,
    hidden: tuple[str, ...] | None = None,
    stderr: str = "",
) -> AcpSessionProvider:
    """A real session provider over a handle whose first prompt fails with *frame*."""
    handle = MagicMock()
    handle.session_id = "codex-sess-1"
    handle.memory_mode = "persistent"

    async def prompt(_message: str):
        _raise_acp_error(frame, backend=backend)
        yield  # pragma: no cover - makes this an async generator

    handle.prompt = prompt
    runtime = _runtime(backend=backend, hidden=hidden, stderr=stderr)
    runtime.is_alive.return_value = True
    runtime._process = MagicMock(returncode=None)
    runtime._last_activity = 0.0
    return AcpSessionProvider(handle, runtime)


async def _turn_error(provider: AcpSessionProvider) -> AcpError:
    with pytest.raises(AcpError) as caught:
        async for _event in provider.stream("hello"):
            pass
    return caught.value


@pytest.mark.asyncio
async def test_an_aws_auth_failure_at_the_first_turn_names_the_mask_once():
    error = await _turn_error(_turn_provider(_TURN_AWS_FRAME))
    text = str(error)
    assert text.startswith(_TURN_AWS_FRAME["data"])
    assert text.count(_note()) == 1
    # Only the text changes: the classifier's verdict rides on the same object.
    assert error.transient is False


@pytest.mark.asyncio
async def test_an_aws_auth_failure_at_a_turn_names_the_cookie_store_the_mask_hides():
    error = await _turn_error(_turn_provider(_TURN_AWS_FRAME, hidden=_COOKIE_MASK))
    text = str(error)
    assert "~/.midway" in text
    assert text.count(_note(hidden=_COOKIE_MASK)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        # Captured from codex-acp 2.15.0 over codex 0.177.4 and 0.179.0, with
        # ``aws.credential_export`` exiting 3 or never answering.
        "stream disconnected before completion: failed to load AWS credentials: "
        "AWS credential export command exited with exit status: 3",
        "stream disconnected before completion: failed to load AWS credentials: "
        "AWS credential export command timed out after 30000 ms",
    ],
    ids=["exit", "hang"],
)
async def test_a_failed_credential_export_at_a_turn_gets_the_export_note_once(reason):
    # The error the session handle raises for that turn (the reason, written as
    # the turn's text; test_codex_terminal_error_fidelity replays the frames).
    frame = {"code": -32603, "message": "Internal error", "data": reason}
    error = await _turn_error(_turn_provider(frame, hidden=_COOKIE_MASK))
    text = str(error)
    export_note = acp_runtime_start.credential_mask_export_note(ACP_BACKEND_CODEX, _COOKIE_MASK)
    assert text.startswith(reason)
    assert text.count(export_note) == 1
    # The credential_process advice is not this user's fix.
    assert _note(hidden=_COOKIE_MASK) not in text


def test_the_export_note_names_the_hidden_stores_and_both_steps():
    note = acp_runtime_start.credential_mask_export_note(ACP_BACKEND_CODEX, _COOKIE_MASK)
    assert "~/.midway" in note
    assert "~/.aws (all but ~/.aws/config)" in note
    # A bot's pin outranks the default, and a chat keeps the harness it was made on.
    assert "For a bot, pick another Agent harness in that bot's settings." in note
    assert note.endswith(
        "For other chats, pick another harness in Settings \u2192 Agent Harness, "
        "then start a new chat."
    )
    assert "credential_process" not in note


# Not captured: the captured export reason came as turn text, not stderr. This is
# the same reason as a stderr line, to pin the order rule the tail uses.
_EXPORT_STDERR = (
    "ERROR codex: stream disconnected before completion: failed to load AWS credentials: "
    "AWS credential export command exited with exit status: 3"
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stderr, expected",
    [
        # An earlier export failure, then this start's own credential-load failure.
        (f"{_EXPORT_STDERR}\n{_AWS_STDERR}", "auth"),
        # An earlier credential-load failure, then this start's export failure.
        (f"{_AWS_STDERR}\n{_EXPORT_STDERR}", "export"),
    ],
    ids=["export-then-auth", "auth-then-export"],
)
async def test_the_newest_stderr_failure_picks_the_note(stderr, expected):
    error = await _start_error(
        _runtime(hidden=_COOKIE_MASK, stderr=stderr, session_exc=AcpRuntimeError(_AUTH_RPC_ERROR))
    )
    text = str(error)
    export_note = acp_runtime_start.credential_mask_export_note(ACP_BACKEND_CODEX, _COOKIE_MASK)
    auth_note = _note(hidden=_COOKIE_MASK)
    assert text.count(export_note if expected == "export" else auth_note) == 1
    assert (auth_note if expected == "export" else export_note) not in text


@pytest.mark.asyncio
async def test_the_failures_own_text_outranks_an_older_stderr_line():
    # The tail's last line is an export failure, but this start's own error
    # names a credential-load failure: the error decides.
    error = await _start_error(
        _runtime(
            hidden=_COOKIE_MASK,
            stderr=_EXPORT_STDERR,
            session_exc=AcpRuntimeError(f"{_AUTH_RPC_ERROR}: failed to load AWS credentials"),
        )
    )
    text = str(error)
    assert text.count(_note(hidden=_COOKIE_MASK)) == 1
    assert (
        acp_runtime_start.credential_mask_export_note(ACP_BACKEND_CODEX, _COOKIE_MASK) not in text
    )


@pytest.mark.asyncio
async def test_a_turn_failure_that_is_not_an_aws_auth_failure_gets_no_note():
    error = await _turn_error(_turn_provider(_TURN_OTHER_FRAME))
    assert _note() not in str(error)


@pytest.mark.asyncio
async def test_an_old_aws_stderr_line_does_not_name_the_mask_on_a_later_turn_failure():
    # The stderr tail spans the runtime's life; a turn matches its own error only.
    error = await _turn_error(_turn_provider(_TURN_OTHER_FRAME, stderr=_AWS_STDERR))
    assert _note() not in str(error)


@pytest.mark.asyncio
async def test_an_unmasked_turn_failure_gets_no_note():
    error = await _turn_error(_turn_provider(_TURN_AWS_FRAME, hidden=()))
    assert str(error) == _TURN_AWS_FRAME["data"]


@pytest.mark.asyncio
async def test_a_turn_failure_that_already_names_the_mask_is_not_doubled():
    noted = dict(_TURN_AWS_FRAME, data=f"{_TURN_AWS_FRAME['data']} {_note()}")
    error = await _turn_error(_turn_provider(noted))
    assert str(error).count(_note()) == 1


@pytest.mark.asyncio
async def test_the_kiro_turn_path_never_calls_the_mask_helper():
    # harness-parity H13: kiro compares the backend against the table and stops.
    provider = _turn_provider(_TURN_AWS_FRAME, backend=ACP_BACKEND_KIRO)
    with patch("kiro_crew.providers.acp_runtime_start._name_credential_mask") as name_helper:
        error = await _turn_error(provider)
    name_helper.assert_not_called()
    assert _note(ACP_BACKEND_KIRO) not in str(error)
