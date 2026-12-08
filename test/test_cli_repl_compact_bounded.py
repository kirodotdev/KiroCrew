"""The ``kirocrew chat`` REPL's automatic compaction must not hold the prompt for hours.

``provider.compact()`` is the prompt turn that sends ``/compact``. The REPL runs it
through ``messaging.commands.start_compaction``, which bounds it, and then restarts
the provider, which is what frees the context. A backend that streams without ever
ending that turn must not keep the REPL from reaching the restart.
"""

from __future__ import annotations

import asyncio
import types
from unittest.mock import AsyncMock

import pytest

from kiro_crew.testing.wait import finished

_BOUND = 0.05


class _ReplProvider:
    """A provider at 99% context whose ``compact()`` hangs, or finishes at once."""

    def __init__(self, *, hang_forever: bool) -> None:
        self.manual_compact_unsupported_backend = None
        self.compact_started = asyncio.Event()
        self._hang_forever = hang_forever
        self.compact = AsyncMock(side_effect=self._compact)
        self.shutdown = AsyncMock()
        self.start = AsyncMock()

    async def _compact(self, *_args, **_kwargs) -> None:
        self.compact_started.set()
        if self._hang_forever:
            await asyncio.Event().wait()

    def context_usage_pct(self) -> float:
        return 99.0


def _bound(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.messaging import commands

    monkeypatch.setattr(
        commands,
        "COMPACT_PROMPT_TIMEOUT_SECS",
        _BOUND,  # flake-ok: above 0 so the stalled compact() starts before the bound fires
        raising=False,
    )


def _repl(monkeypatch: pytest.MonkeyPatch, provider: _ReplProvider):
    import kiro_crew.cli_chat as cli_chat

    lines = iter(["hello"])

    def fake_input(_prompt: str = "") -> str:
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(cli_chat, "_send_and_print", AsyncMock())
    cfg = types.SimpleNamespace(session=types.SimpleNamespace(autocompact_pct=70.0))
    return cli_chat._interactive(provider, cfg)


@pytest.mark.asyncio
async def test_repl_compaction_on_a_stalled_backend_still_restarts(monkeypatch):
    _bound(monkeypatch)
    provider = _ReplProvider(hang_forever=True)

    await finished(_repl(monkeypatch, provider), "REPL compaction on a backend that never ends")

    assert provider.compact_started.is_set(), "the stalled compact() was never reached"
    provider.shutdown.assert_awaited_once()
    provider.start.assert_awaited_once()


@pytest.mark.asyncio
async def test_repl_compaction_that_finishes_is_awaited_once_then_restarts(monkeypatch):
    provider = _ReplProvider(hang_forever=False)

    await finished(_repl(monkeypatch, provider), "REPL compaction on a healthy backend")

    provider.compact.assert_awaited_once()
    provider.shutdown.assert_awaited_once()
    provider.start.assert_awaited_once()
