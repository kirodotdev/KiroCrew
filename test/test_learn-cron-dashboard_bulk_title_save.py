from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import chat_title, chat_title_bulk, create_rate_limit
from kiro_crew.dashboard.chat_title_bulk import run_bulk_titles
from kiro_crew.dashboard.state import _ChatSlot

SPEC = Path(__file__).resolve().parents[1] / "docs/system-specs/modules/learn-cron-dashboard.md"


@pytest.fixture(autouse=True)
def _fresh_budget():
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


def _spec_text() -> str:
    return " ".join(SPEC.read_text(encoding="utf-8").split())


def test_the_spec_says_a_failed_bulk_save_keeps_the_previous_title_unpushed() -> None:
    text = _spec_text()

    assert (
        "the new title waits in `_title_staged` until its save lands, so a failed save "
        "leaves the previous title on screen with no push and marks the slot dirty"
    ) in text
    assert (
        "a cancel during the save lets the save finish, so a save that landed keeps the "
        "new title and pushes it to every live tab that took it"
    ) in text
    assert not re.search(r"\b(puts?|restores?) the previous title", text)


@pytest.mark.asyncio
async def test_a_failed_bulk_save_keeps_the_previous_title_unpushed(monkeypatch) -> None:
    async def generate(state, slot):
        return "New title"

    saves: list[tuple[str, str, str]] = []

    async def not_saved(
        state, slot, *, still_current=None, require_write=False, may_overwrite=None, stage=None
    ):
        saves.append((slot.key, slot.title, slot._title_staged[1]["title"]))
        return False

    monkeypatch.setattr(chat_title_bulk, "_model_manual_title", generate)
    monkeypatch.setattr(chat_title, "_persist_title", not_saved)
    slot = _ChatSlot("s")
    slot.messages.append({"role": "user", "content": "about s"})
    slot._title_origin = "user"
    slot.title = "Old title"
    slot._titled = True
    pushed: list[str] = []
    state = SimpleNamespace(
        _slots={"s": slot},
        _background_tasks=set(),
        push_slot_title=lambda key, title, **kw: pushed.append(title),
    )
    run = chat_title_bulk._BulkTitleRun(id=1, total=1)

    await run_bulk_titles(state, [slot], include_renamed=True, run=run)

    assert (slot.title, slot._title_origin, slot._title_staged) == ("Old title", "user", None)
    assert saves == [("s", "Old title", "New title")]
    assert pushed == []
    assert slot._dirty is True
    assert run.failed == 1
