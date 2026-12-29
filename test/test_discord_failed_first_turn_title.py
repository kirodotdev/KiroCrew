"""A Discord conversation whose first message failed is still titled from it.

The ledger stores a conversation's title only from a record whose ``is_new`` is
true. A first turn that raised after it took its session, with its runtime still
running, leaves that session in place, so the next message reuses it and is not
new: only the failed record can store the opener as the title.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_discord import (
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _cfg,
    _Ev,
    _inbound,
    _prime_live,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.discord.transport_dispatch import DiscordDispatcher
from kiro_crew.history import ConversationLog

OPENER = "plan the quarterly launch review"


class _FailsFirstProvider(FakeProvider):
    """The first stream raises (the transient model error); later ones answer."""

    def __init__(self) -> None:
        super().__init__()
        self.streams = 0

    async def stream(self, message: str) -> Any:
        self.streams += 1
        if self.streams == 1:
            raise RuntimeError("The model failed to generate a response (transient error)")
        yield _Ev(EVENT_TEXT_CHUNK, text="Here is the plan.")
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")


class _OneSession(FakeSessions):
    """One session for the key: created by the first claim, reused after it."""

    def __init__(self, provider: FakeProvider) -> None:
        super().__init__()
        self._provider = provider
        self.claims = 0

    async def get_or_create(self, key: str, **kw: Any) -> Any:
        self.claims += 1
        self.last_provider = self._provider
        return self._provider, self.claims == 1, False


@pytest.mark.asyncio
@pytest.mark.parametrize("then_answered", [False, True], ids=["first-turn-only", "then-answered"])
async def test_a_conversation_whose_first_turn_failed_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then_answered: bool
) -> None:
    sess = _OneSession(_FailsFirstProvider())
    cfg = _cfg()
    _prime_live(cfg)
    conv_log = ConversationLog(base_dir=tmp_path)
    titles: list[str] = []
    set_title = conv_log.set_title

    def _counted(key: str, title: str) -> None:
        titles.append(title)
        set_title(key, title)

    monkeypatch.setattr(conv_log, "set_title", _counted)
    d = DiscordDispatcher(
        sessions=sess,  # type: ignore[arg-type]
        ctx_builder=FakeCtx(),  # type: ignore[arg-type]
        cfg=cfg,
        allowed_user_ids={"u1"},
        allowed_thread_ids=None,
        agent=None,
        conv_log=conv_log,
    )
    d.client = FakeClient()  # type: ignore[assignment]

    await d.handle_message(_inbound(OPENER))
    if then_answered:
        await d.handle_message(_inbound("and the budget?"))

    assert sess.failures, "the first turn did not fail"
    assert bool(sess.successes) is then_answered
    assert titles == [OPENER]
    assert conv_log.get_metadata(d._session_key("u1", "")).get("title") == OPENER
