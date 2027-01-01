"""The Scheduling port in process (``scheduling.local_port``) on a real chat wakes store.

A caller's id makes a retry the same write, and only the same: another text, time, rights
or agents under that id is ``conflict``. ``delete`` reaches only its own address's
schedules and keeps the store's audit names; ``page`` is ``list``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.scheduling import api, chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.scheduling.local_port import LocalScheduling

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
OTHER = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}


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


#: 2100-01-01 UTC: one-time schedules that never come due while a test runs.
LATER = 4_102_444_800


def _at(delay: float = 600) -> dict[str, Any]:
    return {"at_ts": float(LATER + delay)}


@pytest.mark.asyncio
async def test_the_same_id_again_is_one_schedule(key: None, home: Path) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        when = _at()
        first = await port.put(id="0000000a", to=CHAT.inbox, when=when, text="check", follows=True)
        again = await port.put(id="0000000a", to=CHAT.inbox, when=when, text="check", follows=True)
        assert first == again and first["id"] == "0000000a"
        assert [row["id"] for row in (await port.page(to=CHAT.inbox))["rows"]] == ["0000000a"]
        job = wakes.cron.get_job("0000000a")
        assert job is not None and job.header.startswith("w1:1:")
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "second"),
    [(True, False), (False, True), (True, wake_rights.LISTED), (wake_rights.LISTED, True)],
    ids=["fewer", "more", "listed for all", "all for listed"],
)
async def test_the_same_id_with_other_rights_is_a_conflict(
    key: None, home: Path, first: Any, second: Any
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        when = _at()
        await port.put(id="0000000b", to=CHAT.inbox, when=when, text="check", follows=first)
        with pytest.raises(api.Refused) as refused:
            await port.put(id="0000000b", to=CHAT.inbox, when=when, text="check", follows=second)
        assert refused.value.code == api.CONFLICT
        job = wakes.cron.get_job("0000000b")
        assert job is not None and len(wakes._jobs_of(CHAT)) == 1
        # The first schedule keeps the rights it was given.
        assert chat_wakes._stored_rights(job) == first
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"text": "other"},
        {"when": _at(660)},
        {"agents": ("reviewer",)},
        {"to": OTHER.inbox},
        {"stop": 1_000.0},
    ],
    ids=["text", "time", "agents", "chat", "kept pause"],
)
async def test_the_same_id_for_another_schedule_is_a_conflict(
    key: None, home: Path, change: dict[str, Any]
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        asked: dict[str, Any] = {"when": _at(), "text": "check", "follows": True}
        await port.put(id="0000000c", to=CHAT.inbox, **asked)
        args = {"to": CHAT.inbox, **asked, **change}
        with pytest.raises(api.Refused) as refused:
            await port.put(id="0000000c", **args)
        assert refused.value.code == api.CONFLICT
        assert len(wakes.cron.list_jobs(include_disabled=True)) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_rights_that_no_key_can_tell_are_a_conflict(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        when = _at()
        await port.put(id="0000000d", to=CHAT.inbox, when=when, text="check", follows=False)

        def missing() -> bytes:
            raise RuntimeError("no key")

        monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", missing)
        with pytest.raises(api.Refused) as refused:
            await port.put(id="0000000d", to=CHAT.inbox, when=when, text="check", follows=False)
        assert refused.value.code == api.CONFLICT
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_retry_of_the_last_place_is_not_too_many(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "WAKES_MAX", 2)
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        when = _at()
        await port.put(id="00000001", to=CHAT.inbox, when=when, text="one", follows=True)
        await port.put(id="00000002", to=CHAT.inbox, when=when, text="two", follows=True)
        again = await port.put(id="00000002", to=CHAT.inbox, when=when, text="two", follows=True)
        assert again["id"] == "00000002"
        with pytest.raises(api.Refused) as refused:
            await port.put(id="00000003", to=CHAT.inbox, when=when, text="three", follows=True)
        assert refused.value.code == api.TOO_MANY
        assert "2 schedules already" in str(refused.value)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "0000000", "000000000", "0000000G", "../../x1", "ABCDEF01"])
async def test_an_id_not_of_the_engines_form_is_refused(key: None, home: Path, bad: str) -> None:
    wakes = await _wakes()
    try:
        with pytest.raises(api.Refused) as refused:
            await LocalScheduling(wakes).put(
                id=bad, to=CHAT.inbox, when=_at(), text="check", follows=True
            )
        assert refused.value.code == api.BAD_ARGUMENTS
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_delete_reaches_only_its_own_address_and_keeps_the_audit_names(
    key: None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        mine = await wakes.schedule(CHAT, "mine", _at(), follows=True)
        theirs = await wakes.schedule(OTHER, "theirs", _at(), follows=True)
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
async def test_page_is_the_list_and_covers_each_row_once(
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
        assert (await port.page(to=CHAT.inbox)) == {"rows": listed, "next": None}
        assert await api.listed(port, to=CHAT.inbox) == listed
        monkeypatch.setattr(api, "PAGE_ROWS", 3)
        first = await port.page(to=CHAT.inbox)
        rest = await port.page(to=CHAT.inbox, after=first["next"])
        assert first["rows"] + rest["rows"] == listed and rest["next"] is None
        assert await api.listed(port, to=CHAT.inbox) == listed
        with pytest.raises(api.Refused) as refused:
            await port.page(to=CHAT.inbox, after="ffffffff")
        assert refused.value.code == api.NOT_FOUND
        assert await port.page(to="not an address") == {"rows": [], "next": None}
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_cron_schedule_with_a_random_field_retries_as_the_same(
    key: None, home: Path
) -> None:
    wakes = await _wakes()
    port = LocalScheduling(wakes)
    try:
        when = {"cron_expr": "R 9 * * *", "timezone": "UTC"}
        first = await port.put(id="0000000e", to=CHAT.inbox, when=when, text="daily", follows=True)
        again = await port.put(id="0000000e", to=CHAT.inbox, when=when, text="daily", follows=True)
        assert first == again
    finally:
        await wakes.stop()


def test_the_port_says_its_version() -> None:
    assert LocalScheduling(SimpleNamespace()).version() == api.PORT_VERSION == 1


def test_the_local_form_has_every_call_of_the_port_in_its_shape() -> None:
    import inspect

    calls = [name for name in vars(api.SchedulingPort) if not name.startswith("_")]
    assert calls == ["put", "delete", "page", "ended", "forget", "version"]
    for name in calls:
        port = inspect.signature(getattr(api.SchedulingPort, name))
        local = inspect.signature(getattr(LocalScheduling, name))
        assert str(port) == str(local), name
        assert inspect.iscoroutinefunction(getattr(api.SchedulingPort, name)) == (
            inspect.iscoroutinefunction(getattr(LocalScheduling, name))
        ), name
