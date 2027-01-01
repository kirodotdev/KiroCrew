from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Iterator
from unittest import mock

import pytest

from kiro_crew import platform_compat_files
from kiro_crew.acp import client_start
from kiro_crew.acp import client_transport as transport_mod
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import pi as pi_mod
from kiro_crew.agent_sdk.backends import ACP_BACKEND_PI
from kiro_crew.testing.wait import await_until

NONCE = "0123456789abcdef0123456789abcdef"


def _held(*_args, **_kwargs):
    exc = PermissionError(13, "held", "kirocrew_pi_gate_mcp.json")
    setattr(exc, "winerror", 32)
    raise exc


@pytest.fixture
def handoff(tmp_path, monkeypatch) -> Iterator[str]:
    monkeypatch.setattr(pi_mod, "_pi_gate_artifact_dir", lambda: str(tmp_path))
    monkeypatch.setattr(platform_compat_files, "_RMTREE_BACKOFF_SECONDS", 0)
    real_unlink = os.unlink
    path = pi_mod.publish_pi_mcp_handoff(NONCE, b"{}")
    yield path
    if os.path.exists(path):
        real_unlink(path)


@pytest.mark.asyncio
async def test_a_sharing_violation_is_retried_until_the_holder_lets_go(
    handoff, monkeypatch
) -> None:
    real_unlink = os.unlink
    calls: list[str] = []

    def held_once(path, *args, **kwargs):
        calls.append(str(path))
        if len(calls) == 1:
            _held()
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", held_once)
    monkeypatch.setattr(os, "remove", held_once)

    outcome = await asyncio.gather(
        asyncio.to_thread(pi_mod.discard_pi_mcp_handoff, handoff), return_exceptions=True
    )

    assert outcome == [None]
    assert calls == [handoff, handoff]
    assert not os.path.exists(handoff)


@pytest.mark.asyncio
async def test_a_delete_still_held_keeps_the_file_for_the_session_reset(
    tmp_path, handoff, monkeypatch
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    real_unlink, real_remove = os.unlink, os.remove
    monkeypatch.setattr(os, "unlink", _held)
    monkeypatch.setattr(os, "remove", _held)

    outcome = await asyncio.gather(client._discard_pi_mcp_handoff(), return_exceptions=True)

    assert [type(error) for error in outcome] == [PermissionError]
    assert client._pi_mcp_handoff == (handoff, b"{}")
    assert os.path.exists(handoff)
    monkeypatch.setattr(os, "unlink", real_unlink)
    monkeypatch.setattr(os, "remove", real_remove)

    client._reset_state()

    assert client._pi_mcp_handoff == ("", b"")
    assert not os.path.exists(handoff)


@pytest.mark.asyncio
async def test_a_reset_that_cannot_delete_the_handoff_deletes_it_at_the_next_pi_start(
    tmp_path, handoff, monkeypatch
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    real_remove = os.remove

    def _hold_the_handoff(path, *args, **kwargs):
        if str(path) == handoff:
            _held()
        real_remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", _hold_the_handoff)
    client._reset_state()

    assert client._pi_mcp_handoff == ("", b"")
    assert os.path.exists(handoff)

    monkeypatch.setattr(os, "remove", real_remove)
    next_start = pi_mod.publish_pi_mcp_handoff("f" * 32, b"{}")

    assert not os.path.exists(handoff)
    assert os.path.exists(next_start)


def test_a_reset_and_a_retry_that_cannot_delete_the_handoff_log_a_warning(
    tmp_path, handoff, monkeypatch, caplog
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    monkeypatch.setattr(os, "remove", _held)
    caplog.set_level("WARNING", logger="kiro_crew.acp.client")

    client._reset_state()
    after_reset = [r.getMessage() for r in caplog.records]
    assert NONCE not in caplog.text
    caplog.clear()
    pi_mod._retry_held_pi_mcp_handoffs()
    after_retry = [r.getMessage() for r in caplog.records]
    assert NONCE not in caplog.text

    warning = "could not remove the pi MCP handoff file (errno 13)"
    assert after_reset == [warning]
    assert after_retry == [warning]
    assert os.path.exists(handoff)


def _answer_the_handshake(client, monkeypatch) -> None:
    sent: list[str] = []

    async def _send(method, _params):
        sent.append(method)
        return len(sent)

    async def _wait(rid, **_kwargs):
        method = sent[rid - 1]
        if method == "initialize":
            return {"protocolVersion": 1, "agentCapabilities": {}}
        if method == "session/new":
            return {"sessionId": "s-new"}
        return {}

    async def _work_dir():
        return str(client._work_dir)

    monkeypatch.setattr(client, "_send_request", _send)
    monkeypatch.setattr(client, "_wait_for_response", _wait)
    monkeypatch.setattr(client, "_session_work_dir", _work_dir)
    monkeypatch.setattr(transport_mod, "_drain_notifications", mock.AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("registration_fails", [False, True], ids=["registered", "refused"])
async def test_a_held_handoff_file_does_not_change_how_a_start_ends(
    tmp_path, handoff, monkeypatch, registration_fails
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    _answer_the_handshake(client, monkeypatch)
    registration_error = RuntimeError("registration failed")

    async def _verify(_client):
        if registration_fails:
            raise registration_error

    held: list[str] = []
    real_unlink, real_remove = os.unlink, os.remove

    def _hold_the_handoff(real):
        def _delete(path, *args, **kwargs):
            if str(path) == handoff:
                held.append(handoff)
                _held()
            real(path, *args, **kwargs)

        return _delete

    monkeypatch.setattr(client_start, "verify_registration", _verify)
    monkeypatch.setattr(os, "unlink", _hold_the_handoff(real_unlink))
    monkeypatch.setattr(os, "remove", _hold_the_handoff(real_remove))

    if registration_fails:
        with pytest.raises(RuntimeError) as raised:
            await client._initialize_session()
        assert raised.value is registration_error
    else:
        await client._initialize_session()
    assert held
    assert os.path.exists(handoff)
    assert client._pi_mcp_handoff == (handoff, b"{}")


@pytest.mark.asyncio
async def test_a_held_delete_logs_no_part_of_the_handoff_name(
    tmp_path, handoff, monkeypatch, caplog
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    monkeypatch.setattr(os, "unlink", _held)
    monkeypatch.setattr(os, "remove", _held)
    caplog.set_level("DEBUG")

    outcome = await asyncio.gather(client._discard_pi_mcp_handoff(), return_exceptions=True)

    assert [type(error) for error in outcome] == [PermissionError]
    assert caplog.records
    logged = caplog.text
    assert NONCE not in logged
    assert os.path.basename(handoff) not in logged
    assert "kirocrew_pi_gate" not in logged
    assert "errno 13" in logged
    assert "a withheld path" in logged
    raised = outcome[0]
    assert isinstance(raised, PermissionError)
    assert "kirocrew_pi_gate" not in str(raised)
    assert raised.filename is None
    assert raised.__cause__ is None and raised.__context__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cancels", [1, 2, "sweep"], ids=["cancelled", "cancelled-twice", "every-task-cancelled"]
)
@pytest.mark.parametrize("held", [False, True], ids=["deleted", "still-held"])
async def test_a_cancelled_delete_settles_before_the_handoff_is_kept_or_forgotten(
    tmp_path, handoff, monkeypatch, caplog, held, cancels
) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    released: list[bool] = []
    real_discard = pi_mod.discard_pi_mcp_handoff

    def _blocked(path):
        loop.call_soon_threadsafe(entered.set)
        released.append(release.wait())
        if held:
            _held()
        real_discard(path)

    monkeypatch.setattr(pi_mod, "discard_pi_mcp_handoff", _blocked)

    running = asyncio.all_tasks()
    discarding = asyncio.ensure_future(client._discard_pi_mcp_handoff())
    try:
        await await_until(entered, what="the delete reaching the executor")
        if cancels == "sweep":
            for task in asyncio.all_tasks() - running:
                task.cancel()
            await asyncio.sleep(0)
        else:
            for _ in range(cancels):
                discarding.cancel()
                await asyncio.sleep(0)
        assert not discarding.done()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await await_until(discarding, what="the cancelled delete")

    assert released == [True]
    if held:
        assert client._pi_mcp_handoff == (handoff, b"{}")
        assert os.path.exists(handoff)
        assert "errno 13" in caplog.text
    else:
        assert client._pi_mcp_handoff == ("", b"")
        assert not os.path.exists(handoff)
        assert "errno" not in caplog.text


@pytest.mark.asyncio
async def test_a_delete_that_cannot_start_keeps_the_handoff(tmp_path, handoff, monkeypatch) -> None:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_PI)
    client._pi_mcp_handoff = (handoff, b"{}")
    loop = asyncio.get_running_loop()

    def _shut_down(*_args, **_kwargs):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(loop, "run_in_executor", _shut_down)

    with pytest.raises(RuntimeError):
        await client._discard_pi_mcp_handoff()

    assert client._pi_mcp_handoff == (handoff, b"{}")
    assert os.path.exists(handoff)
