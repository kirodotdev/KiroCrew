"""``AcpSessionProvider.new_conversation``: which session key and runtime end the old session.

Off, as on main, the key and the runtime are read after ``old.destroy()`` returns,
so a rekey or a runtime swap that lands while destroy is awaited is what
``teardown_confirmed`` and ``note_unconfirmed_close`` see. The background end
(``end_old_in_background``, a fabric pool worker) keeps the values it took at the call.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV, runtime_fabric_on


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.is_alive.return_value = True
    runtime._process = MagicMock(returncode=None)
    runtime._last_activity = 0.0
    runtime.acp_backend = ""
    runtime._work_dir = "/tmp/ws"
    runtime._agent = "kirocrew"
    runtime._unconfirmed_teardowns = set()
    fresh = MagicMock(session_id="fresh-sid", memory_mode="persistent", is_turn_active=False)
    fresh.destroy = AsyncMock()
    runtime.create_session = AsyncMock(return_value=fresh)
    return runtime


def _provider_swapping_during_destroy(monkeypatch):
    old = MagicMock(session_id="old-sid", memory_mode="persistent", is_turn_active=False)
    first = _runtime()
    provider = AcpSessionProvider(old, first, session_key="key-before")
    second = _runtime()

    async def _destroy():
        # A rekey and a runtime swap land while destroy is awaited.
        provider._session_key = "key-after"
        provider._runtime = second

    old.destroy = AsyncMock(side_effect=_destroy)
    seen: list[tuple] = []
    monkeypatch.setattr(
        "kiro_crew.acp.session_provider_new_conversation.teardown_confirmed",
        lambda rt, sid, *, killed: seen.append(("confirmed", rt, sid)) or False,
    )
    monkeypatch.setattr(
        "kiro_crew.bot_chat_app_tools.note_unconfirmed_close",
        lambda key, rt, sid: seen.append(("noted", key, rt, sid)),
    )
    return provider, first, second, seen


@pytest.mark.asyncio
async def test_off_the_old_session_is_ended_with_the_key_and_runtime_after_destroy(monkeypatch):
    # Expected values taken by running this body against main at MAIN_BASE.
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    provider, _first, second, seen = _provider_swapping_during_destroy(monkeypatch)

    assert not runtime_fabric_on()
    await provider.new_conversation()

    assert seen == [("confirmed", second, "old-sid"), ("noted", "key-after", second, "old-sid")]


@pytest.mark.asyncio
async def test_on_a_background_end_keeps_the_key_and_runtime_taken_at_the_call(monkeypatch):
    from kiro_crew.acp import session_provider_new_conversation as module

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    provider, first, _second, seen = _provider_swapping_during_destroy(monkeypatch)
    before = set(module._ENDING)

    assert runtime_fabric_on()
    await provider.new_conversation(end_old_in_background=True)
    for task in set(module._ENDING) - before:
        await task

    assert seen == [("confirmed", first, "old-sid"), ("noted", "key-before", first, "old-sid")]
