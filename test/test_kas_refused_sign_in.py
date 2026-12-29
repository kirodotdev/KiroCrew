"""A chat Kiro refuses under a valid sign-in is never called signed out.

KAS answers a refused credential, an account whose subscription is not active yet and
a token refused before its expiry with one sentence. The turn renews the sign-in once
and runs once more on a new engine, which alone draws the new token. Only a refused
renewal shows the sign-in card.

A real :class:`TokenStore`, session handle and dashboard turn; replaced are the HTTP
refresh and the engine, which keeps the token it drew at its start, as KAS does.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from test_chat_session_not_found_recovery import _client, _drain, _state, _wire

from kiro_crew.acp.kas_host_auth import answer_get_access_token, token_digest
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, JsonRpcMessage
from kiro_crew.auth.refresh import RefreshRejected
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_REQUEST_ID = "69c7830a-1b2c-4d5e-8f90-0123456789ab"
_REFUSED = {
    "code": -32000,
    "message": f"Access denied. Please check your authentication. (Request ID: {_REQUEST_ID})",
    "data": {"errorType": "AccessDeniedError", "requestId": _REQUEST_ID},
}


def _token(access_token: str) -> KasToken:
    return KasToken(
        access_token=access_token,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="Google",
        identity="social",
        refresh_token="rt-value",
        profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
    )


@pytest.fixture
def vault(tmp_path, monkeypatch):
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: home)
    store = TokenStore(home)
    store.save(_token("at-1"))
    return store


class _Kiro:
    """The service and the engines on it. *accepts* names the tokens Kiro takes."""

    def __init__(self, accepts: set[str]) -> None:
        self.accepts = accepts
        self.engines: list[str] = []
        self.prompts: list[str] = []
        self.rewinds = 0

    async def start(self, *_args, **_kwargs):
        token = (await answer_get_access_token())["accessToken"]
        self.engines.append(token)
        rt = AcpRuntime(sandbox_mode="off")
        rt._acp_backend = ACP_BACKEND_KAS
        rt._kas_host_auth = True
        rt._kas_served_token_digest = token_digest(token)
        handle = AcpSessionHandle("s1", asyncio.Queue(), rt)

        async def stream(message):
            self.prompts.append(message)
            taken = token in self.accepts
            if taken:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
            answer = {"result": {"stopReason": "end_turn"}} if taken else {"error": _REFUSED}
            handle._queue.put_nowait(JsonRpcMessage(id=7, **answer))
            async for event in handle._dispatch_events(7, timeout=FALLBACK_TIMEOUT_SECS):
                yield event

        async def rewind():
            self.rewinds += 1
            return True

        client = _client(stream)
        client.discard_unanswered_prompt = rewind
        return client, True, False


async def _send(tmp_path, monkeypatch, kiro: _Kiro, *refreshes):
    """Send one message; returns the slot and the refresh double."""
    from kiro_crew.dashboard.chat import _run_chat

    state = _state(tmp_path, monkeypatch)
    _wire(state, MagicMock())
    client = (await kiro.start())[0]

    async def claim(*_args, **_kwargs):
        return client, True, False

    async def reset(*_args, **_kwargs):
        nonlocal client
        client = (await kiro.start())[0]

    state.sessions.get_or_create = AsyncMock(side_effect=claim)
    state.sessions.reset = AsyncMock(side_effect=reset)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    refresh = AsyncMock(side_effect=list(refreshes))
    with patch("kiro_crew.auth.refresh._refresh", refresh):
        await _run_chat(state, slot, "hello", _directive_user_origin=True)
        await _drain(state)
    return slot, refresh


def _notices(slot) -> list[tuple[str | None, str | None]]:
    rows = [m for m in slot.messages if m.get("role") == "error"]
    metas = [m.get("meta") or {} for m in rows]
    return [(meta.get("kind"), meta.get("notice")) for meta in metas]


_RETRYING = ("transient_retry", "sign_in_renewed_retrying")
_SIGNED_IN = (None, "signed_in_refused")


@pytest.mark.asyncio
async def test_a_token_refused_early_is_renewed_and_the_turn_runs_once_more(
    vault, tmp_path, monkeypatch
):
    kiro = _Kiro(accepts={"at-2"})
    slot, refresh = await _send(tmp_path, monkeypatch, kiro, _token("at-2"))
    assert _notices(slot) == [_RETRYING]
    assert kiro.engines == ["at-1", "at-2"]
    assert kiro.prompts == ["hello", "hello"]
    # The refused copy left the history the new engine loads.
    assert kiro.rewinds == 1
    assert refresh.await_count == 1


@pytest.mark.asyncio
async def test_no_subscription_ends_signed_in_after_one_renewal_and_one_retry(
    vault, tmp_path, monkeypatch
):
    kiro = _Kiro(accepts=set())
    slot, refresh = await _send(tmp_path, monkeypatch, kiro, _token("at-2"), _token("at-3"))
    assert _notices(slot) == [_RETRYING, _SIGNED_IN]
    last = [m["content"] for m in slot.messages if m.get("role") == "error"][-1]
    assert "You're signed in" in last and _REQUEST_ID in last
    assert "Not signed in" not in last
    assert (len(kiro.engines), len(kiro.prompts), refresh.await_count) == (2, 2, 1)


@pytest.mark.asyncio
async def test_the_next_message_works_once_the_subscription_is_active(vault, tmp_path, monkeypatch):
    kiro = _Kiro(accepts=set())
    slot, _ = await _send(tmp_path, monkeypatch, kiro, _token("at-2"))
    assert _notices(slot)[-1] == _SIGNED_IN
    kiro.accepts.add("at-2")
    slot, refresh = await _send(tmp_path, monkeypatch, kiro)
    assert _notices(slot) == []
    assert refresh.await_count == 0


@pytest.mark.asyncio
async def test_a_refused_renewal_shows_the_sign_in_card(vault, tmp_path, monkeypatch):
    kiro = _Kiro(accepts=set())
    slot, _ = await _send(tmp_path, monkeypatch, kiro, RefreshRejected("refused"))
    assert [kind for kind, _ in _notices(slot)] == ["auth_required"]
    assert kiro.prompts == ["hello"]


@pytest.mark.asyncio
async def test_a_renewal_that_cannot_reach_the_issuer_is_not_a_sign_out(
    vault, tmp_path, monkeypatch
):
    kiro = _Kiro(accepts=set())
    slot, _ = await _send(tmp_path, monkeypatch, kiro, aiohttp.ServerDisconnectedError())
    # Nothing was renewed, so a new engine would be served the refused token again.
    assert _notices(slot) == [_SIGNED_IN]
    assert kiro.prompts == ["hello"]


@pytest.mark.asyncio
async def test_an_engine_that_does_not_use_crews_sign_in_keeps_its_error(vault):
    from kiro_crew.acp.kas_refused_sign_in import raise_prompt_error
    from kiro_crew.acp.transport_errors import AcpError

    rt = AcpRuntime(sandbox_mode="off")
    with pytest.raises(AcpError) as raised:
        await raise_prompt_error(rt, _REFUSED, None, backend=ACP_BACKEND_KAS)
    assert raised.value.auth_required is True


@pytest.mark.parametrize("retry", [True, False])
def test_every_surface_words_it_without_a_sign_in(retry):
    from kiro_crew import llm_helpers
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.acp_failover_chain import runtime_verdict
    from kiro_crew.credential_errors import KIRO_REFUSED_TEXT

    err = AcpError(KIRO_REFUSED_TEXT, transient=False)
    err.signed_in_refused = True
    err.credential_reload = retry
    assert llm_helpers.acp_error_is_session_not_found(err) is retry
    assert llm_helpers.acp_error_needs_sign_in(err) is False
    # A configured fallback harness still takes over, as it did.
    assert runtime_verdict(err) == "auth"
    assert llm_helpers.credential_give_up_text(str(err)) == KIRO_REFUSED_TEXT
    assert "cloud credentials" not in llm_helpers.credential_retry_notice(str(err))


@pytest.mark.asyncio
async def test_resume_on_the_final_row_sends_the_refused_message_again(
    vault, tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat_handlers import unsent_resend

    slot, _ = await _send(tmp_path, monkeypatch, _Kiro(accepts=set()), _token("at-2"))
    assert _notices(slot)[-1] == _SIGNED_IN
    resend = unsent_resend(slot.messages, slot._unsent_resends)
    assert resend is not None and resend[0] == "hello"
