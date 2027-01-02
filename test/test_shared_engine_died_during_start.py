"""A session being built on a shared engine that dies is built again on another one.

One engine carries many chats, so its death reaches every chat that was still joining
it. Those chats sent nothing yet: ``chat_share_fabric`` marks the failure and
``claims_fabric.get_or_create`` starts the session once more, inside the same claim.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import claims_fabric
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.providers import chat_share_fabric
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.start_priority import StartPriority

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEY = "dashboard:chat-start-died-1"


class _Runtime:
    acp_backend = "kas"

    def __init__(self, alive: bool) -> None:
        self._alive = alive

    def is_alive(self) -> bool:
        return self._alive


def _placement() -> Any:
    placement = object.__new__(chat_share_fabric.ChatSharePlacement)
    placement.joined, placement.lease = True, None
    return placement


@pytest.mark.asyncio
@pytest.mark.parametrize(("alive", "marked"), [(False, True), (True, False)])
async def test_only_a_failure_on_a_dead_shared_engine_is_marked(alive: bool, marked: bool) -> None:
    failure = RuntimeError("Runtime exited while waiting for managed MCP readiness")
    await _placement().abandon(_Runtime(alive), None, failure)
    assert getattr(failure, claims_fabric.SHARED_ENGINE_DIED, False) is marked


async def _claim(monkeypatch: pytest.MonkeyPatch, outcomes: list[Any]) -> tuple[Any, int, int]:
    """``get_or_create`` over a start that raises or returns each of *outcomes* in turn."""
    calls = 0

    async def held(_manager: Any, _key: str, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        outcome = outcomes[calls - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(claims_fabric, "_get_or_create_held", held)
    monkeypatch.setattr(claims_fabric, "_live_session", lambda *_a: None)
    monkeypatch.setattr(claims_fabric, "claim_throttle", lambda *_a: None)
    monkeypatch.setattr(claims_fabric, "bind_throttle", lambda *_a: None)
    budget_key = claims_fabric.canonical_key(KEY)
    result: Any
    try:
        result = await claims_fabric.get_or_create(
            object(),  # type: ignore[arg-type]
            KEY,
            start_priority=StartPriority.FOREGROUND,
            focus_resume=False,
        )
    except Exception as exc:
        result = exc
    held_claims = AGENT_BUDGET._held.get(budget_key)
    claims = 0 if held_claims is None else held_claims.claims
    while AGENT_BUDGET.holds(budget_key):
        AGENT_BUDGET.release(budget_key)
    return result, calls, claims


def _died() -> RuntimeError:
    exc = RuntimeError("Runtime exited while waiting for managed MCP readiness")
    setattr(exc, claims_fabric.SHARED_ENGINE_DIED, True)
    return exc


@pytest.mark.asyncio
async def test_the_claim_starts_the_session_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = (object(), True, False)
    assert await _claim(monkeypatch, [_died(), opened]) == (opened, 2, 1)


@pytest.mark.asyncio
async def test_a_second_death_reaches_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    second = _died()
    assert await _claim(monkeypatch, [_died(), second]) == (second, 2, 0)


@pytest.mark.asyncio
async def test_any_other_failure_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    refused = RuntimeError("signed out")
    assert await _claim(monkeypatch, [refused]) == (refused, 1, 0)


@pytest.mark.asyncio
async def test_a_message_already_sent_is_never_sent_again_by_the_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the start is made again. Once the claim handed the session over, the engine's
    death belongs to the turn's own recovery: the claim neither starts nor sends again."""
    sent: list[str] = []

    class _Provider:
        async def prompt(self, text: str) -> None:
            sent.append(text)
            raise _died()

    opened, starts, _claims = await _claim(monkeypatch, [_died(), (_Provider(), True, False)])
    assert starts == 2 and sent == []  # the start was made again with nothing sent
    with pytest.raises(RuntimeError):
        await opened[0].prompt("hello")
    assert sent == ["hello"]


@pytest.mark.asyncio
async def test_a_start_on_a_shared_engine_names_no_process_of_its_own(tmp_path: Path) -> None:
    """A stop waits until the processes its start names have ended (``fenced_start``), and
    the shared engine carries other chats."""
    provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    provider._client._work_dir = str(tmp_path)
    provider._client._agent = "kirocrew"
    provider._client._resume_session_id = ""
    engine = MagicMock(spawn=AsyncMock(side_effect=asyncio.CancelledError))
    share = MagicMock(spec=chat_share_fabric.ChatSharePlacement)

    async def place(found: Any, _scratch: Any) -> Any:
        return await found()

    share.place = AsyncMock(side_effect=place)
    provider._prejoined_chat_share = share
    with patch("kiro_crew.providers.acp.AcpRuntime", side_effect=[MagicMock(), engine]):
        with pytest.raises(asyncio.CancelledError):
            await provider._start_kiro_runtime_impl({}, {})
    engine.spawn.assert_awaited_once()
    assert provider._starting_runtimes == ()
