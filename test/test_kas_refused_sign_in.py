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
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from test_chat_session_not_found_recovery import _client, _drain, _state, _wire

from kiro_crew.acp.kas_host_auth import answer_get_access_token, token_digest
from kiro_crew.acp.kas_transport import METHOD_KAS_AUTH_GET_ACCESS_TOKEN
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, JsonRpcMessage
from kiro_crew.auth.login import control_plane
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

    def __init__(self, accepts: set[str], *, asks_again: bool = False) -> None:
        self.accepts = accepts
        # The engine asks for a new token when refused, and sends once more with it.
        self.asks_again = asks_again
        self.sent: list[str] = []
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
        rt.send_response = AsyncMock()
        handle = AcpSessionHandle("s1", asyncio.Queue(), rt)

        async def stream(message):
            nonlocal token
            self.prompts.append(message)
            self.sent.append(token)
            if token not in self.accepts and self.asks_again:
                await rt._answer_host_request(
                    9, METHOD_KAS_AUTH_GET_ACCESS_TOKEN, {"forceRefresh": True}
                )
                token = rt.send_response.await_args.args[1]["accessToken"]
                self.sent.append(token)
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
    assert "couldn't confirm your access" in last and _REQUEST_ID in last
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


@pytest.mark.asyncio
async def test_an_engine_that_renews_by_itself_ends_signed_in_with_one_renewal(
    vault, tmp_path, monkeypatch
):
    kiro = _Kiro(accepts=set(), asks_again=True)
    slot, refresh = await _send(tmp_path, monkeypatch, kiro, _token("at-2"), _token("at-3"))
    assert _notices(slot) == [_SIGNED_IN]
    assert (kiro.sent, len(kiro.engines), refresh.await_count) == (["at-1", "at-2"], 1, 1)


@pytest.mark.asyncio
async def test_an_engine_that_renews_by_itself_answers_with_no_retry_row(
    vault, tmp_path, monkeypatch
):
    kiro = _Kiro(accepts={"at-2"}, asks_again=True)
    slot, refresh = await _send(tmp_path, monkeypatch, kiro, _token("at-2"))
    assert _notices(slot) == []
    assert (kiro.sent, len(kiro.engines), refresh.await_count) == (["at-1", "at-2"], 1, 1)


async def _refused_again(kiro: _Kiro) -> str:
    """Another engine (a chat title's) is refused; returns the token it is then served."""
    client = (await kiro.start())[0]
    with pytest.raises(Exception, match="confirm your access"):
        async for _event in client.stream("title"):
            pass
    return kiro.sent[-1]


@pytest.mark.asyncio
async def test_a_renewed_token_is_renewed_again_only_after_the_window(vault, monkeypatch):
    from kiro_crew.acp import kas_refused_sign_in

    kiro = _Kiro(accepts=set(), asks_again=True)
    refresh = AsyncMock(side_effect=[_token("at-2"), _token("at-3")])
    monkeypatch.setattr("kiro_crew.auth.refresh._refresh", refresh)
    assert await _refused_again(kiro) == "at-2"
    assert await _refused_again(kiro) == "at-2"
    assert refresh.await_count == 1
    for digest in kas_refused_sign_in._renewed_at:
        kas_refused_sign_in._renewed_at[digest] -= kas_refused_sign_in.RENEWED_TOKEN_SECS + 1
    assert await _refused_again(kiro) == "at-3"
    assert refresh.await_count == 2


@pytest.mark.asyncio
async def test_a_new_sign_in_inside_the_window_is_served_at_once(vault, monkeypatch):
    kiro = _Kiro(accepts=set(), asks_again=True)
    refresh = AsyncMock(side_effect=[_token("at-2")])
    monkeypatch.setattr("kiro_crew.auth.refresh._refresh", refresh)
    client = (await kiro.start())[0]
    with pytest.raises(Exception, match="confirm your access"):
        async for _event in client.stream("first"):
            pass
    vault.save(_token("at-new"))
    kiro.accepts.add("at-new")
    async for _event in client.stream("second"):
        pass
    assert kiro.sent == ["at-1", "at-2", "at-2", "at-new"]
    assert refresh.await_count == 1


_USED = "arn:aws:codewhisperer:us-east-1:111122223333:profile/USED"
_OTHER = "arn:aws:codewhisperer:us-east-1:111122223333:profile/OTHER"


def _company_vault(vault, **changes) -> None:
    vault.delete("social")
    token = replace(
        _token("at-1"), provider="Enterprise", identity="identity_center", profile_arn=_USED
    )
    vault.save(replace(token, **changes))


def _profiles(monkeypatch, *arns: str, incomplete: bool = False, error=None) -> AsyncMock:
    listing = control_plane.ProfileListing(
        [control_plane.KiroProfile(arn, "n") for arn in arns], "u", 1, incomplete
    )
    asked = AsyncMock(return_value=listing, side_effect=error)
    monkeypatch.setattr(control_plane, "list_available_profiles", asked)
    monkeypatch.setattr("kiro_crew.auth.service._relay_viewer_cps_url", AsyncMock(return_value=""))
    return asked


@pytest.mark.asyncio
async def test_a_deleted_profile_is_said_at_once_with_no_renewal(vault, tmp_path, monkeypatch):
    _company_vault(vault)
    asked = _profiles(monkeypatch, _OTHER)
    slot, refresh = await _send(tmp_path, monkeypatch, _Kiro(set()))
    assert _notices(slot) == [(None, "kiro_profile_gone")]
    row = next(m for m in slot.messages if m.get("role") == "error")
    assert "Your Kiro profile is no longer available." in row["content"]
    refresh.assert_not_awaited()
    asked.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("listed", "changes"),
    [
        ({"arns": (_USED, _OTHER)}, {}),  # still there
        ({"arns": ()}, {}),  # none listed
        ({"arns": (_OTHER,), "incomplete": True}, {}),  # a host did not answer
        ({"arns": (_OTHER,), "error": aiohttp.ClientConnectionError()}, {}),
        ({"arns": (_OTHER,)}, {"identity": "social", "provider": "Google"}),
    ],
)
async def test_nothing_else_is_called_a_deleted_profile(
    vault, tmp_path, monkeypatch, listed, changes
):
    _company_vault(vault, **changes)
    _profiles(monkeypatch, *listed.pop("arns"), **listed)
    renewed = replace(vault.resolve(), access_token="at-2")
    slot, refresh = await _send(tmp_path, monkeypatch, _Kiro(set()), renewed)
    assert _notices(slot)[-1] == (None, "signed_in_refused")
    refresh.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"profile_arn": _OTHER}, {"access_token": "at-2"}, None])
async def test_a_sign_in_changed_while_the_list_was_read_is_not_blamed(vault, monkeypatch, change):
    from kiro_crew.acp.kas_refused_profile import profile_gone

    _company_vault(vault)
    asked = _profiles(monkeypatch, _OTHER)

    async def read(*_args, **_kwargs):
        if change is None:
            vault.delete("identity_center")
        else:
            vault.save(replace(vault.resolve(), **change))
        return asked.return_value

    asked.side_effect = read
    assert await profile_gone(vault, token_digest("at-1")) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("answered_by", "gone"), [("https://viewer", False), ("u", True)])
async def test_a_list_of_the_relay_viewer_alone_proves_nothing(
    vault, monkeypatch, answered_by, gone
):
    from kiro_crew.acp.kas_refused_profile import profile_gone

    _company_vault(vault)
    asked = _profiles(monkeypatch, _OTHER)
    asked.return_value.url = answered_by
    viewer = AsyncMock(return_value="https://viewer")
    monkeypatch.setattr("kiro_crew.auth.service._relay_viewer_cps_url", viewer)
    assert await profile_gone(vault, token_digest("at-1")) is gone


@pytest.mark.asyncio
async def test_one_deadline_covers_the_whole_check(vault, monkeypatch):
    from kiro_crew.acp import kas_refused_profile

    _company_vault(vault)
    asked = _profiles(monkeypatch, _OTHER)

    async def never() -> str:
        await asyncio.Event().wait()
        return ""

    monkeypatch.setattr("kiro_crew.auth.service._relay_viewer_cps_url", never)
    monkeypatch.setattr(kas_refused_profile, "CHECK_TIMEOUT_SECS", 0)
    assert await kas_refused_profile.profile_gone(vault, token_digest("at-1")) is False
    asked.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_profile_list_reads_the_proxy_off_the_event_loop(monkeypatch):
    threads = []
    session = MagicMock()
    session.post.side_effect = aiohttp.ClientConnectionError()
    monkeypatch.setattr(
        control_plane, "resolve_proxy", lambda _url: threads.append(threading.current_thread())
    )
    with pytest.raises(aiohttp.ClientConnectionError):
        await control_plane.list_available_profiles("t", region="us-east-1", session=session)
    assert threads and threading.main_thread() not in threads


@pytest.mark.asyncio
async def test_a_profile_changed_since_the_engine_started_is_not_blamed(vault, monkeypatch):
    _company_vault(vault)
    asked = _profiles(monkeypatch, _OTHER)
    from kiro_crew.acp.kas_refused_profile import profile_gone

    assert await profile_gone(vault, token_digest("another token")) is False
    asked.assert_not_awaited()
