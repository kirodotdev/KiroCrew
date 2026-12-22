"""The tier a chat's next session really starts at, for the sandbox-floor tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from kiro_crew import chat_sandbox_floor
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager


def share_store(monkeypatch, state) -> None:
    """Point every ``ConversationLog()`` at *state*'s own store, as in a gateway."""
    directory = state.conversation_log._dir
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: directory)


def session_manager(tier: str = "auto") -> SessionManager:
    """A real manager whose factory spawns at the key's tier, as the real factory does."""
    cfg = KiroCrewConfig()
    cfg.agent.sandbox = tier

    def factory(key: str, **kwargs: object) -> MagicMock:
        provider = MagicMock(cwd="/ws", memory_mode="persistent", spawn_identity="", _runtime=None)
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_alive.return_value = provider.is_process_alive.return_value = True
        provider.has_active_turn.return_value = False
        provider.runtime_abort_target.return_value = None
        provider.sandbox_mode = chat_sandbox_floor.session_tier(manager._cfg.agent.sandbox, key)
        return provider

    manager = SessionManager(cfg, provider_factory=factory)
    return manager


async def started_tier(key: str) -> str:
    """Cold-start *key* through ``SessionManager.get_or_create``; the tier it started at."""
    manager = session_manager()
    try:
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
        return provider.sandbox_mode
    finally:
        await manager.close_all()
