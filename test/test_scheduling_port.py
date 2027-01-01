"""The Scheduling port in process (``scheduling.local_port``) on a real chat wakes store.

``delete`` reaches only its own address's schedules and keeps the store's audit names;
``list_page`` is ``ChatWakes.list``, and :func:`~kiro_crew.scheduling.api.listed` reads it in the
order people see.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.scheduling import api
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.scheduling.local_port import LocalScheduling

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
OTHER = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
#: 2100-01-01 UTC: one-time schedules that never come due while a test runs.
LATER = 4_102_444_800


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


def _orch() -> Any:
    bell = SimpleNamespace(push=lambda note: None)
    state = SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell)
    return SimpleNamespace(dashboard_state=state)


async def _wakes() -> ChatWakes:
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    return wakes


def _at(delay: float = 600) -> dict[str, Any]:
    return {"at_ts": float(LATER + delay)}


@pytest.mark.asyncio
async def test_delete_reaches_only_its_own_address_and_keeps_the_audit_names(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        mine = await wakes.schedule(CHAT, "mine", _at(), follows=True)
        theirs = await wakes.schedule(OTHER, "theirs", _at(), follows=True)
        assert wakes.cron is not None
        removed: list[tuple[str, str, str]] = []
        remove = wakes.cron.remove_job_async

        async def spy(job_id: str, *, actor: str, source: str) -> bool:
            removed.append((job_id, actor, source))
            return await remove(job_id, actor=actor, source=source)

        monkeypatch.setattr(wakes.cron, "remove_job_async", spy)
        assert not await port.delete(to=CHAT.inbox, id=theirs["id"], actor="ann", source="x")
        assert not await port.delete(to="not an address", id=mine["id"])
        assert wakes.cron.get_job(theirs["id"]) is not None
        assert await port.delete(to=CHAT.inbox, id=mine["id"], actor="ann", source="dashboard")
        assert await port.delete(to=OTHER.inbox, id=theirs["id"])
        assert removed == [
            (mine["id"], "ann", "dashboard"),
            (theirs["id"], "agent", "schedule tool"),
        ]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_list_page_is_the_list_and_covers_each_row_once(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        # Two due at once: the page keeps the order the list gives them.
        for delay in (900, 300, 300, 600):
            await wakes.schedule(CHAT, f"in {delay}", _at(delay), follows=True)
        await wakes.schedule(OTHER, "not mine", _at(), follows=True)
        listed = await wakes.list(CHAT)
        assert [row["text"] for row in listed] == ["in 300", "in 300", "in 600", "in 900"]
        assert (await port.list_page(to=CHAT.inbox)) == {"rows": listed, "next": None}
        assert await api.listed(port, to=CHAT.inbox) == listed
        monkeypatch.setattr(api, "PAGE_ROWS", 3)
        first = await port.list_page(to=CHAT.inbox)
        rest = await port.list_page(to=CHAT.inbox, after=first["next"])
        assert first["rows"] + rest["rows"] == listed and rest["next"] is None
        assert await api.listed(port, to=CHAT.inbox) == listed
        with pytest.raises(api.Refused) as refused:
            await port.list_page(to=CHAT.inbox, after="ffffffff")
        assert refused.value.code == api.NOT_FOUND
        assert await port.list_page(to="not an address") == {"rows": [], "next": None}
    finally:
        await wakes.stop()


def test_the_local_form_has_every_call_of_the_port_in_its_shape() -> None:
    calls = [name for name in vars(api.SchedulingPort) if not name.startswith("_")]
    assert calls == ["delete", "list_page"]
    for name in calls:
        port, local = getattr(api.SchedulingPort, name), getattr(LocalScheduling, name)
        assert str(inspect.signature(port)) == str(inspect.signature(local)), name
        assert inspect.iscoroutinefunction(port) and inspect.iscoroutinefunction(local), name
