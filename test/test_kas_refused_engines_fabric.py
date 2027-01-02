"""A shared engine on a sign-in Kiro refused takes no new chat (runtime fabric on).

Pins kas-auth.md: once Crew has renewed a token Kiro refused early, every engine served
the refused one is closed to new chats, so the turn's retry gets an engine that asks for
the new token. A real :class:`TokenStore` and lease table; the HTTP refresh is replaced.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import runtime_ownership
from kiro_crew.acp.chat_runtime_sharing_fabric import POOL_PRINCIPAL, ChatRuntimeKey
from kiro_crew.acp.kas_host_auth import answer_get_access_token, token_digest
from kiro_crew.acp.kas_refused_sign_in import raise_prompt_error
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.testing.ids import unallocatable_pids

_REFUSED = {
    "code": -32000,
    "message": "Access denied. Please check your authentication.",
    "data": {"errorType": "AccessDeniedError"},
}
#: The engines' pids, which no live process can own.
_PIDS = unallocatable_pids(6)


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
def refresh(tmp_path, monkeypatch) -> AsyncMock:
    """A person signed in with ``at-1``, whose one renewal gives ``at-2``."""
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: home)
    TokenStore(home).save(_token("at-1"))
    double = AsyncMock(side_effect=[_token("at-2")])
    monkeypatch.setattr("kiro_crew.auth.refresh._refresh", double)
    return double


def _key(sandbox_mode: str) -> ChatRuntimeKey:
    return ChatRuntimeKey.build(
        work_dir=None,
        agent="",
        sandbox_mode=sandbox_mode,
        extra_env=None,
        acp_backend=ACP_BACKEND_KAS,
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        trust_scope=(POOL_PRINCIPAL, "", ""),
    )


class _Engines:
    """Chats placed on real leases; each new engine asks Crew for its token once."""

    def __init__(self, table: runtime_ownership.RuntimeOwnership) -> None:
        self.table = table
        self.started: list[AcpRuntime] = []
        self._leases: dict[str, object] = {}

    async def _start(self) -> AcpRuntime:
        runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
        runtime._process = SimpleNamespace(returncode=None, pid=_PIDS[len(self.started)])
        runtime._kas_host_auth = True
        token = (await answer_get_access_token())["accessToken"]
        runtime._kas_served_token_digest = token_digest(token)
        self.started.append(runtime)
        return runtime

    async def place(self, chat: str, sandbox_mode: str = "workspace") -> AcpRuntime:
        """Give *chat* an engine, once it has left the one it had."""
        if chat in self._leases:
            await self.table.release(self._leases.pop(chat))
        placed = await self.table.acquire(
            _key(sandbox_mode), f"dashboard:{chat}", self._start, cap=8
        )
        self._leases[chat] = placed.lease
        return placed.runtime


@pytest.fixture
def engines(fabric_off_and_on, monkeypatch) -> _Engines:
    kind = FabricRuntimeOwnership if fabric_off_and_on else runtime_ownership.RuntimeOwnership
    table = kind()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)
    return _Engines(table)


async def _refused_on(runtime: AcpRuntime) -> AcpError:
    with pytest.raises(AcpError) as raised:
        await raise_prompt_error(runtime, _REFUSED, None, backend=ACP_BACKEND_KAS)
    assert raised.value.signed_in_refused is True
    return raised.value


@pytest.mark.asyncio
async def test_a_refused_chats_retry_gets_an_engine_with_the_renewed_token(
    fabric_off_and_on, engines, refresh
):
    old = await engines.place("chat-1")
    assert await engines.place("chat-2") is old
    # An engine these chats cannot join, on the same token.
    other = await engines.place("chat-3", "off")
    assert other is not old

    assert (await _refused_on(old)).credential_reload is True

    again = await engines.place("chat-1")
    third = await engines.place("chat-4", "off")
    if not fabric_off_and_on:  # As on main: the chat shares its old engine again.
        assert (again, third) == (old, other)
        return
    assert again is not old and third is not other
    assert again._kas_served_token_digest == token_digest("at-2")
    assert third._kas_served_token_digest == token_digest("at-2")

    # The chat that stayed is refused on its own turn: no second renewal, and it moves over.
    assert (await _refused_on(old)).credential_reload is True
    assert await engines.place("chat-2") is again
    assert refresh.await_count == 1


@pytest.mark.asyncio
async def test_a_renewed_token_refused_too_closes_no_engine(engines, refresh):
    old = await engines.place("chat-1")
    await _refused_on(old)
    renewed = await engines.place("chat-2", "off")

    assert (await _refused_on(renewed)).credential_reload is False

    assert await engines.place("chat-3", "off") is renewed


@pytest.mark.asyncio
async def test_the_turn_still_runs_again_when_the_close_fails(
    runtime_fabric_on, refresh, monkeypatch
):
    table = FabricRuntimeOwnership()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)
    old = await _Engines(table).place("chat-1")

    def broken(_match):
        raise RuntimeError("the lease table is gone")

    monkeypatch.setattr(table, "close_runtimes_to_joins", broken)
    assert (await _refused_on(old)).credential_reload is True
