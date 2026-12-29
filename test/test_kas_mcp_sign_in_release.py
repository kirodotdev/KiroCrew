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
from types import SimpleNamespace
from typing import Any

import pytest
from session_handle_helpers import bare_session_handle
from test_kas_mcp_sign_in import (
    _UNSIGNED,
    MCP_SIGN_IN_HEADER,
    _sent_prompt_texts,
    _status,
    _turn_handle,
    _user_turn,
)

from kiro_crew import mcp_grant_kas
from kiro_crew.acp import batch_guard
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


def _asks(runtime: AcpRuntime, session_id: str, url: str = _URL, *, apart: bool = False) -> Any:
    """A chat of *runtime* that wants a sign-in for its server ``notes`` at *url*."""
    runtime._session_queues[session_id] = asyncio.Queue()
    return bare_session_handle(
        session_id,
        runtime=runtime,
        _mcp_sign_in_wanted={"notes"},
        _mcp_sign_in_needed={"notes"},
        _mcp_sign_in_kept_apart={"notes"} if apart else set(),
        _mcp_sign_in_asked=set(),
        _mcp_network_urls={"notes": url},
        _oauth_emitted_servers=set(),
    )


@pytest.fixture
def shared_engine(runtime_fabric_on, monkeypatch, tmp_path):
    """An engine two chats share, each reset it is sent, and the answer to the next one."""
    from kiro_crew.acp import kas_mcp_sign_in_line_fabric

    api = SimpleNamespace(sent=[], answer=asyncio.Event(), secrets=None, signs_in=True)
    # A session waits until a sign-in of its own was sent, which connects it.
    monkeypatch.setattr(
        kas_mcp_sign_in_line_fabric,
        "_waits_for_sign_in",
        lambda _runtime, sid, _name: (sid, True) not in api.sent,
    )

    async def send_and_await(method, params, timeout=0):
        api.sent.append((params["sessionId"], params["startOAuth"]))
        if len(api.sent) == 1:
            await _reset_under_the_hold(api.secrets)
            await api.answer.wait()  # the consent page is open
            if api.signs_in:
                stored = {"key": _TOKENS, "value": _sign_in("R2")}
                await api.secrets.answer(kss.METHOD_SECRET_STORE, stored)
        return {"success": True}

    async def start() -> AcpRuntime:
        _, api.secrets = await _saved_sign_in(tmp_path)
        runtime = _runtime(api.secrets)
        monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
        return runtime

    api.start = start
    return api


async def _all_ended(runtime: AcpRuntime) -> None:
    while runtime._answer_tasks:
        await finished(asyncio.gather(*runtime._answer_tasks), "every attempt")


@pytest.mark.asyncio
async def test_a_sign_in_in_line_takes_no_hold_from_the_one_that_runs(shared_engine):
    """The running one's tokens end its own hold, so every chat reads them from the vault."""
    runtime = await shared_engine.start()
    first, second = (_asks(runtime, sid, apart=True) for sid in ("s1", "s2"))
    first._offer_mcp_sign_in()
    await until_parked(shared_engine.answer)
    second._offer_mcp_sign_in()
    assert runtime._mcp_sign_in == ("s1", "notes")
    shared_engine.answer.set()
    await _all_ended(runtime)
    # The second chat only reconnects: the first one's sign-in is its own too.
    assert shared_engine.sent == [("s1", True), ("s2", False)]
    assert not shared_engine.secrets.holds_apart(_NAMES)
    assert await _get(shared_engine.secrets, _TOKENS) == {"value": _sign_in("R2")}


@pytest.mark.asyncio
async def test_a_server_of_the_same_name_elsewhere_still_gets_its_sign_in(shared_engine):
    runtime = await shared_engine.start()
    shared_engine.signs_in = False
    elsewhere = "https://elsewhere.example/mcp"
    first, second = _asks(runtime, "s1"), _asks(runtime, "s2", elsewhere, apart=True)
    first._offer_mcp_sign_in()
    second._offer_mcp_sign_in()
    names = mcp_grant_kas.kas_saved_sign_in_names(elsewhere)
    assert not shared_engine.secrets.holds_apart(names)
    held: list[bool] = []
    begin = runtime._run_mcp_sign_in

    async def started(session_id: str, name: str) -> None:
        held.append(shared_engine.secrets.holds_apart(names))
        await begin(session_id, name)

    runtime._run_mcp_sign_in = started  # type: ignore[method-assign]
    shared_engine.answer.set()
    await _all_ended(runtime)
    assert shared_engine.sent == [("s1", True), ("s2", True)]
    assert held[-1], "its reset must not delete the saved sign-in"


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["ready", "failed"])
async def test_a_chat_in_line_waits_for_a_consent_still_open(shared_engine, monkeypatch, ends):
    """The engine answers 60 s in with the page still open: no grant exists yet."""
    from kiro_crew.acp import kas_mcp_sign_in_line_fabric as line

    states = {"s1": "awaiting_auth", "s2": "awaiting_auth", "s3": "awaiting_auth"}

    def listed(_runtime: Any, session_id: str, _server: str, bucket: str) -> bool:
        if session_id != "s1" and (session_id, True) in shared_engine.sent:
            return bucket == "ready"
        return states[session_id] == bucket

    monkeypatch.setattr(line, "_CONSENT_POLL_SECS", 0)
    monkeypatch.setattr(line, "_listed", listed)
    monkeypatch.setattr(
        line, "_waits_for_sign_in", lambda r, s, n: listed(r, s, n, "awaiting_auth")
    )
    runtime = await shared_engine.start()
    first, second, third = (_asks(runtime, sid) for sid in ("s1", "s2", "s3"))
    first._offer_mcp_sign_in()
    second._offer_mcp_sign_in()
    shared_engine.answer.set()
    await async_wait_until(lambda: line._OPEN.get(runtime))
    third._offer_mcp_sign_in()  # one that asks now waits too, with the slot free
    assert shared_engine.sent == [("s1", True)] and runtime._mcp_sign_in is None
    states["s1"] = ends
    await _all_ended(runtime)
    if ends == "ready":
        assert sorted(shared_engine.sent[1:]) == [("s2", False), ("s3", False)]
    else:
        assert shared_engine.sent[1] == ("s2", True)


@pytest.mark.asyncio
async def test_a_sign_in_that_waits_for_another_chats_reconnect_starts_and_the_model_is_told(
    runtime_fabric_on, monkeypatch
):
    """The status reaches the chat's MCP report before its queue, as the engine reader does it."""
    handle, queue = _turn_handle([])
    runtime = handle._runtime
    handle._mcp_report = runtime._open_mcp_report("s1", [{"name": "remote"}])
    del runtime.begin_mcp_sign_in
    monkeypatch.setattr(runtime, "is_alive", lambda: True)
    building, resets = asyncio.Event(), []

    async def send_and_await(method, params, timeout=0):
        resets.append((params["serverName"], params["startOAuth"]))
        if not params["startOAuth"]:
            await building.wait()
        return {"success": False}

    async def while_the_prompt_is_built(_window):
        building.set()
        await finished(asyncio.gather(*runtime._answer_tasks), "the other chat's re-attempt")

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    monkeypatch.setattr(batch_guard, "refresh_feeding", while_the_prompt_is_built)
    runtime._session_queues["s2"] = asyncio.Queue()
    assert runtime.begin_mcp_reattempt("s2", "aws")
    runtime._fold_mcp_frame("s1", _status(_UNSIGNED))
    queue.put_nowait(_status(_UNSIGNED))
    await _user_turn(handle, "please sign in to remote")

    assert resets == [("aws", False), ("remote", True)]
    assert _sent_prompt_texts(handle)[0].startswith(MCP_SIGN_IN_HEADER)
