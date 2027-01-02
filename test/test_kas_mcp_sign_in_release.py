"""A chat sign-in's hold on the saved MCP sign-in ends with its attempt, on the KAS backend.

A chat message that takes a server for a fresh sign-in keeps that server's saved
sign-in apart from the vault on the session's engine
(``SecretStorageServer.keep_apart``), so the reset deletes none of the vault's
entries. These tests pin that the hold ends with that attempt
(``AcpRuntime._run_mcp_sign_in``): at once when the attempt ended unconnected,
at the attempt's ceiling after any other answer, never on a process that died,
and never for a sign-in that kept nothing apart. Without that end, an abandoned
link leaves every session on the engine reading no saved sign-in, even one the
MCP Servers row saved since.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew import mcp_grant_kas
from kiro_crew.acp import kas_secret_storage as kss
from kiro_crew.acp import runtime_host_requests
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpRuntimeDead
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.testing.wait import async_wait_until, finished, until_parked

_URL = "https://notes.example.edu/mcp"
_NAMES = mcp_grant_kas.kas_saved_sign_in_names(_URL)
_TOKENS = mcp_grant_kas.kas_tokens_entry_name(_URL)
_CLIENT = mcp_grant_kas.kas_client_entry_name(_URL)


def _sign_in(refresh: str) -> str:
    """A ``tokens`` value shaped like the engine's."""
    return json.dumps({"access_token": f"at-{refresh}", "refresh_token": refresh})


async def _saved_sign_in(tmp_path) -> tuple[kss.McpGrantStore, kss.SecretStorageServer]:
    """A vault holding the url's saved sign-in, and a chat engine's secret server on it."""
    vault = kss.McpGrantStore(tmp_path)
    await vault.store(_TOKENS, _sign_in("R1"))
    await vault.store(_CLIENT, "reg-1")
    return vault, kss.SecretStorageServer(vault)


def _runtime(secrets: kss.SecretStorageServer) -> AcpRuntime:
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._session_queues["s1"] = asyncio.Queue()
    runtime._mcp_secret_server = secrets
    return runtime


async def _reset_under_the_hold(secrets: kss.SecretStorageServer) -> None:
    """What the engine's ``startOAuth`` reset does first: clear every credential, register."""
    for name in _NAMES:
        await secrets.answer(kss.METHOD_SECRET_DELETE, {"key": name})
    await secrets.answer(kss.METHOD_SECRET_STORE, {"key": _CLIENT, "value": "reg-2"})


async def _get(secrets: kss.SecretStorageServer, key: str) -> dict:
    return await secrets.answer(kss.METHOD_SECRET_GET, {"key": key})


async def _attempt(runtime: AcpRuntime) -> None:
    assert runtime.begin_mcp_sign_in("s1", "notes") is True
    await finished(asyncio.gather(*runtime._answer_tasks), "the sign-in attempt")
    assert runtime._mcp_sign_in is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", [{"success": False}, TimeoutError()], ids=["unconnected", "no-answer"]
)
async def test_an_attempt_that_ends_unconnected_releases_its_hold_at_once(
    monkeypatch, tmp_path, answer
):
    _, secrets = await _saved_sign_in(tmp_path)
    runtime = _runtime(secrets)
    runtime._mcp_sign_in_apart = secrets.keep_apart(_NAMES)

    async def send_and_await(method, params, timeout=0):
        await _reset_under_the_hold(secrets)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    await _attempt(runtime)

    assert runtime._mcp_sign_in_apart is None
    assert await _get(secrets, _TOKENS) == {"value": _sign_in("R1")}
    assert await _get(secrets, _CLIENT) == {"value": "reg-1"}


@pytest.mark.asyncio
async def test_a_connected_answer_releases_the_hold_at_the_attempts_ceiling(monkeypatch, tmp_path):
    """The engine answers at most 60 s in, while the consent may still complete kept apart.

    So the hold lasts until :data:`_MCP_SIGN_IN_TIMEOUT` past the attempt's start,
    not past the answer. The loop's clock is moved, never waited out.
    """
    _, secrets = await _saved_sign_in(tmp_path)
    runtime = _runtime(secrets)
    runtime._mcp_sign_in_apart = secrets.keep_apart(_NAMES)
    ceiling = runtime_host_requests._MCP_SIGN_IN_TIMEOUT
    answered = asyncio.Event()

    async def send_and_await(method, params, timeout=0):
        await _reset_under_the_hold(secrets)
        await answered.wait()
        return {"success": True}

    async def reads_the_saved_sign_in() -> bool:
        return await _get(secrets, _TOKENS) == {"value": _sign_in("R1")}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    loop = asyncio.get_running_loop()
    real_time = loop.time
    moved = [0.0]
    with monkeypatch.context() as clock:
        clock.setattr(loop, "time", lambda: real_time() + moved[0])
        assert runtime.begin_mcp_sign_in("s1", "notes") is True
        await until_parked(answered)
        # The answer comes half the ceiling after the attempt started.
        moved[0] = ceiling / 2
        answered.set()
        await finished(asyncio.gather(*runtime._answer_tasks), "the sign-in attempt")
        assert await _get(secrets, _TOKENS) == {}
        assert await _get(secrets, _CLIENT) == {"value": "reg-2"}

        moved[0] = ceiling
        await async_wait_until(reads_the_saved_sign_in)
    assert await _get(secrets, _CLIENT) == {"value": "reg-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kept", "answer"),
    [(False, {"success": False}), (True, AcpRuntimeDead("process exited"))],
    ids=["no-hold", "process-died"],
)
async def test_an_attempt_releases_no_hold_it_did_not_make_or_on_a_dead_process(
    monkeypatch, tmp_path, kept, answer
):
    """A hold another sign-in made stays; a dead process's memory goes with it."""
    _, secrets = await _saved_sign_in(tmp_path)
    runtime = _runtime(secrets)
    token = secrets.keep_apart(_NAMES)
    if kept:
        runtime._mcp_sign_in_apart = token

    async def send_and_await(method, params, timeout=0):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    await _attempt(runtime)

    assert await _get(secrets, _TOKENS) == {}


@pytest.mark.asyncio
async def test_a_session_reads_a_sign_in_saved_after_a_chat_sign_in_was_abandoned(
    monkeypatch, tmp_path
):
    """The chat's link is never opened, and the person signs in from the MCP Servers row.

    Once the chat's attempt ends, a fresh session on the same engine reads the
    row's sign-in rather than the abandoned attempt's memory.
    """
    vault, secrets = await _saved_sign_in(tmp_path)
    runtime = _runtime(secrets)
    handle = bare_session_handle(
        "s1",
        runtime=runtime,
        _mcp_sign_in_wanted={"notes"},
        _mcp_sign_in_needed={"notes"},
        _mcp_sign_in_kept_apart={"notes"},
        _mcp_sign_in_asked=set(),
        _mcp_network_urls={"notes": _URL},
        _oauth_emitted_servers=set(),
    )

    async def send_and_await(method, params, timeout=0):
        await _reset_under_the_hold(secrets)
        # The row's own engine saves its sign-in while the chat's link waits.
        await kss.McpGrantStore(tmp_path).store(_TOKENS, _sign_in("R2"))
        return {"success": False}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    handle._offer_mcp_sign_in()
    assert runtime._mcp_sign_in == ("s1", "notes")
    await finished(asyncio.gather(*runtime._answer_tasks), "the sign-in attempt")

    assert runtime._mcp_sign_in_apart is None
    assert await _get(secrets, _TOKENS) == {"value": _sign_in("R2")}
    assert (vault.get(_TOKENS) or ("",))[0] == _sign_in("R2")


@pytest.mark.asyncio
async def test_a_sign_in_on_a_server_another_attempt_holds_takes_the_hold_over(
    monkeypatch, tmp_path
):
    """An accepted sign-in after an earlier chat attempt on the same engine.

    The earlier attempt's hold still waits for its ceiling. The new sign-in keeps
    the names apart under its own hold, so that ceiling drops nothing it stages.
    """
    _, secrets = await _saved_sign_in(tmp_path)
    earlier = secrets.keep_apart(_NAMES)
    runtime = _runtime(secrets)
    handle = bare_session_handle(
        "s1",
        runtime=runtime,
        _mcp_sign_in_wanted={"notes"},
        _mcp_sign_in_needed={"notes"},
        _mcp_sign_in_kept_apart=set(),
        _mcp_sign_in_asked=set(),
        _mcp_network_urls={"notes": _URL},
        _oauth_emitted_servers=set(),
    )
    seen: list[dict] = []

    async def send_and_await(method, params, timeout=0):
        await _reset_under_the_hold(secrets)
        secrets.release_apart(earlier)
        seen.append(await _get(secrets, _CLIENT))
        return {"success": False}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    handle._offer_mcp_sign_in()
    assert runtime._mcp_sign_in_apart not in (None, earlier)
    await finished(asyncio.gather(*runtime._answer_tasks), "the sign-in attempt")

    assert seen == [{"value": "reg-2"}]
    assert await _get(secrets, _CLIENT) == {"value": "reg-1"}


@pytest.mark.asyncio
async def test_a_cancelled_attempt_keeps_its_hold_to_the_ceiling(monkeypatch, tmp_path):
    """Cancelled mid-wait, the engine may still finish the consent kept apart."""
    _, secrets = await _saved_sign_in(tmp_path)
    runtime = _runtime(secrets)
    runtime._mcp_sign_in_apart = secrets.keep_apart(_NAMES)
    ceiling = runtime_host_requests._MCP_SIGN_IN_TIMEOUT
    waiting = asyncio.Event()

    async def send_and_await(method, params, timeout=0):
        await _reset_under_the_hold(secrets)
        await waiting.wait()

    async def reads_the_saved_sign_in() -> bool:
        return await _get(secrets, _TOKENS) == {"value": _sign_in("R1")}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    loop = asyncio.get_running_loop()
    real_time = loop.time
    moved = [0.0]
    with monkeypatch.context() as clock:
        clock.setattr(loop, "time", lambda: real_time() + moved[0])
        assert runtime.begin_mcp_sign_in("s1", "notes") is True
        await until_parked(waiting)
        (task,) = runtime._answer_tasks
        task.cancel()
        await finished(asyncio.gather(task, return_exceptions=True), "the cancelled attempt")
        assert runtime._mcp_sign_in is None
        assert await _get(secrets, _CLIENT) == {"value": "reg-2"}

        moved[0] = ceiling
        await async_wait_until(reads_the_saved_sign_in)
