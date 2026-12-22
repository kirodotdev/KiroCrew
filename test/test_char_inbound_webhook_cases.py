"""Characterization: the inbound webhook cases the case matrix found unpinned.

Event-routing plan, Phase 0, matrix ``inbound.md`` section WH. Each test pins what
``main`` does today for one row (its id opens the docstring), so the Phase 2c
adapter keeps the door's answers. The handler is called directly on a mocked
request (``webhooks_api_helpers``); no port is opened and no agent turn runs.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row
from webhooks_api_helpers import wired_fixture  # noqa: F401
from webhooks_api_helpers import _payload, _req

from kiro_crew import webhooks
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.execution_context import execution_for_store
from kiro_crew.shared_crew.turn_gate import TurnRefused
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture
def permits():
    """Give back any capacity permit a test's accepted call left taken."""
    inherited = H._hook_semaphore._value
    yield
    while H._hook_semaphore._value < inherited:
        H._hook_semaphore.release()


def _bearer_token() -> str:
    raw, _secret, _entry = webhooks.token_store().create("CI runner", False)
    return raw


def _raw_req(raw_body: bytes, token: str):
    req = _req("POST", "/api/hooks/agent", headers={"Authorization": f"Bearer {token}"})
    req.read = AsyncMock(return_value=raw_body)
    return req


def _post(body: dict, token: str):
    return _req("POST", "/api/hooks/agent", body, headers={"Authorization": f"Bearer {token}"})


def _turn_state() -> MagicMock:
    state = MagicMock(memory_startup_task=None)
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.record_failure = AsyncMock()
    state.slack_client = None
    state.owner_id = None
    state.notify = MagicMock()
    return state


def test_a_restart_inside_the_window_admits_a_captured_request_once_more() -> None:
    """WH-22: the replay set lives in memory, so after a gateway restart a captured
    signed request is accepted again while its timestamp is in the window."""
    webhooks._reset_signature_replay()
    secret, stamp, body = "kc_whs_test", 1_700_000_000, b'{"message":"hi"}'
    sig = webhooks.sign_payload(secret, stamp, body)
    args = dict(secret=secret, timestamp=str(stamp), signature=sig, body=body, now=stamp + 1)
    try:
        assert webhooks.verify_signature(**args) is None
        assert webhooks.verify_signature(**args) == webhooks.SIG_ERR_REPLAY
        webhooks._reset_signature_replay()  # the restarted process
        assert webhooks.verify_signature(**args) is None
    finally:
        webhooks._reset_signature_replay()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [b"{not json", b"[1]", b"\xff\xfe"])
async def test_a_body_that_is_not_a_json_object_is_a_400(wired, raw) -> None:
    """WH-25: an authenticated body that is not JSON, not UTF-8 or not an object is
    400 ``invalid_json``, and no turn is claimed."""
    resp = await H.api_hooks_agent(_raw_req(raw, _bearer_token()))
    assert resp.status == 400
    assert (await _payload(resp))["code"] == "invalid_json"
    assert H._hook_inflight_sessions == set()


@pytest.mark.asyncio
async def test_a_message_over_the_cap_is_a_400(wired) -> None:
    """WH-27: a message of 49,999 + 1 characters is 400 ``message_too_long``."""
    body = {"message": "x" * (H._HOOK_MESSAGE_MAX_LEN + 1)}
    resp = await H.api_hooks_agent(_post(body, _bearer_token()))
    assert resp.status == 400
    assert (await _payload(resp))["code"] == "message_too_long"


@pytest.mark.asyncio
async def test_a_session_key_outside_the_hook_namespace_is_a_400(wired) -> None:
    """WH-28: a ``sessionKey`` without the ``hook:`` prefix is 400
    ``session_key_prefix_invalid`` and claims nothing."""
    resp = await H.api_hooks_agent(
        _post({"message": "hi", "sessionKey": "dashboard:x"}, _bearer_token())
    )
    assert resp.status == 400
    assert (await _payload(resp))["code"] == "session_key_prefix_invalid"
    assert H._hook_inflight_sessions == set()


@pytest.mark.asyncio
async def test_a_registration_for_a_temporary_session_is_a_503(wired, permits) -> None:
    """WH-40: a callback whose registration records a non-persistent session is 503
    ``memory_unavailable``; its key claim and the capacity permit are given back."""
    before = H._hook_semaphore._value
    row = {
        "session_key": "hook:tmp",
        "execution_context": execution_for_store("", memory_mode="temporary").to_record(),
        "context_summary": "x",
        "registered_at": 1.0,
    }
    (wired / "hooks.json").write_text(json.dumps({"tmp": row}), encoding="utf-8")
    resp = await H.api_hooks_agent(
        _post({"message": "hi", "sessionKey": "hook:tmp"}, _bearer_token())
    )
    assert resp.status == 503
    assert (await _payload(resp))["code"] == "memory_unavailable"
    assert H._hook_inflight_sessions == set()
    assert H._hook_semaphore._value == before


@pytest.mark.asyncio
async def test_a_turn_fair_admission_refuses_is_an_error_run(wired, monkeypatch) -> None:
    """WH-55: a turn the shared admission refuses ends as an ``error`` run whose
    detail is the refusal, and its key and permit are released."""

    async def refuse(coro, **kwargs):
        coro.close()
        raise TurnRefused(None)

    monkeypatch.setattr(H, "run_admitted_or_raise", refuse)
    (wired / "hooks.json").write_text(json.dumps({}), encoding="utf-8")
    before = H._hook_semaphore._value
    await H._hook_semaphore.acquire()
    H._hook_inflight_sessions.add("hook:refused")
    outcome, text = await H._run_hook_agent(
        _turn_state(), "hook:refused", "go", "Refused", None, False, 60, token_id="wht_1"
    )
    note = str(TurnRefused(None))
    assert (outcome, text) == ("error", note)
    runs = webhooks.run_store().list_runs()
    assert runs[0]["outcome"] == "error"
    assert runs[0]["detail"] == note
    assert "hook:refused" not in H._hook_inflight_sessions
    assert H._hook_semaphore._value == before


@pytest.mark.asyncio
async def test_a_restart_mid_turn_leaves_no_run_record(wired, monkeypatch, permits) -> None:
    """WH-59: an accepted turn lives in memory only. A restart while it runs drops
    the key claim and writes no run, though the caller already got 200.

    Finding: inbound-webhooks.md says the run list records every call; a turn
    lost to a restart is recorded nowhere (``_hook_inflight_sessions`` and the
    runner task are process memory).
    """
    started: list[str] = []
    finished: list[str] = []
    release = asyncio.Event()

    async def run(state, session_key, *args, **kwargs):
        started.append(session_key)
        try:
            await await_until(release, what="the test's release")
        finally:
            H._hook_semaphore.release()
            finished.append(session_key)
        return ("completed", "")

    monkeypatch.setattr(H, "_run_hook_agent", run)
    token = _bearer_token()
    req = _post({"message": "hi", "sessionKey": "hook:lost"}, token)
    req.app["state"]._background_tasks = set()
    resp = await H.api_hooks_agent(req)
    assert resp.status == 200
    await async_wait_until(lambda: started == ["hook:lost"], describe=lambda: f"{started}")
    H._reset_hook_inflight()  # the restarted process remembers no claim
    again = _post({"message": "hi", "sessionKey": "hook:lost"}, token)
    again.app["state"]._background_tasks = set()
    try:
        assert (await H.api_hooks_agent(again)).status == 200
        await async_wait_until(lambda: len(started) == 2, describe=lambda: f"{started}")
        assert [
            r for r in webhooks.run_store().list_runs() if r["session_key"] == "hook:lost"
        ] == []
    finally:
        release.set()
        await async_wait_until(lambda: len(finished) == len(started), describe=lambda: finished)
        H._reset_hook_inflight()
