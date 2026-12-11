"""``decision_cards_transcript.transcript_of``: which transcript a card's thread names."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.decision_cards_transcript import transcript_of


class _Log:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.keys: list[str] = []

    def get_metadata_status(self, key: str):
        self.keys.append(key)
        if self.error is not None:
            raise self.error
        return self.result


@pytest.mark.asyncio
async def test_a_readable_metadata_line_gives_its_created_at() -> None:
    log = _Log(({"created_at": "2026-12-19T03:00:00Z"}, True))
    assert await transcript_of(SimpleNamespace(conversation_log=log), "k") == "2026-12-19T03:00:00Z"
    assert log.keys == ["k"]


@pytest.mark.asyncio
async def test_nothing_on_disk_yet_is_the_empty_identity() -> None:
    assert await transcript_of(SimpleNamespace(), "k") == ""
    assert await transcript_of(SimpleNamespace(conversation_log=_Log()), "") == ""
    assert await transcript_of(SimpleNamespace(conversation_log=_Log(({}, True))), "k") == ""
    assert await transcript_of(SimpleNamespace(conversation_log=_Log((None, True))), "k") == ""


@pytest.mark.asyncio
async def test_a_line_that_cannot_be_read_tells_nothing() -> None:
    unreadable = SimpleNamespace(conversation_log=_Log(({"created_at": "x"}, False)))
    assert await transcript_of(unreadable, "k") is None
    failing = SimpleNamespace(conversation_log=_Log(error=OSError("disk")))
    assert await transcript_of(failing, "k") is None
