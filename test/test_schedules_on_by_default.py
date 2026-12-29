"""Schedules are on for everyone: a local file made at the first schedule, one switch off.

The chat is a recorder (``inbox_worker._receive``); the store, the cron engine and the
signatures are real.
"""

from __future__ import annotations

import asyncio
import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import inbox_worker, wake_receiver
from kiro_crew.mcp_tools.catalog import automation as catalog
from kiro_crew.portable_events.worker import NotNow
from kiro_crew.scheduling import chat_wakes, default_store
from kiro_crew.scheduling.chat_wakes import Conversation
from kiro_crew.testing.wait import async_wait_until, default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = default_store.DEFAULT_ENTRY


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.delenv(default_store.OFF_ENV, raising=False)
    return tmp_path


class Chat:
    def __init__(self) -> None:
        self.taken: list[str] = []
        self.answer: NotNow | None = None

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        if self.answer is not None:
            return self.answer
        self.taken.append(message.delivery_id)
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


def _orch() -> Any:
    state = SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    return SimpleNamespace(dashboard_state=state)


def _files(home: Path) -> list[str]:
    return sorted(str(p.relative_to(home)) for p in home.rglob("*"))


# ── The switch and the default ──


@pytest.mark.parametrize("value", ["0", "false", "no", "off", " OFF "])
def test_the_switch_turns_schedules_off(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(default_store.OFF_ENV, value)
    assert default_store.switched_off()
    assert not catalog.advertised()


def test_the_default_and_a_configured_inbox(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.config.sections_channels import build_channel_servers_config

    monkeypatch.delenv(default_store.OFF_ENV, raising=False)
    assert default_store.effective_entry({}) == ENTRY
    assert build_channel_servers_config({}).wakes == {}
    assert default_store.is_default(default_store.effective_entry({}))
    remote = {"url": "https://inbox.example", "token": "secret://t"}
    assert default_store.effective_entry(remote) == remote
    assert not default_store.is_default(remote)


def test_the_tools_are_listed_by_default_and_not_when_off(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert catalog._store_is_set() is True
    assert [tool["name"] for tool in catalog.advertised()] == ["schedule", "list", "cancel"]
    monkeypatch.setenv(default_store.OFF_ENV, "0")
    assert catalog._store_is_set() is False and catalog.advertised() == []


# ── Nothing is made until the first schedule ──


@pytest.mark.asyncio
async def test_an_unused_feature_makes_no_file_and_starts_nothing(home: Path, chat: Chat) -> None:
    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    wakes = orch._wakes
    try:
        assert wakes.cron is None and wakes.reader._find is None and not wakes.reader._tasks
        assert await wakes.list(CHAT) == [] and not await wakes.cancel(CHAT, "x")
        assert _files(home) == []
    finally:
        await wakes.stop()
    assert _files(home) == []


@pytest.mark.asyncio
async def test_the_first_schedule_makes_the_store_and_works(
    key: None, home: Path, chat: Chat
) -> None:
    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    wakes = orch._wakes
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        assert wakes.cron is not None
        assert (home / "channel-host" / ENTRY["path"]).exists()
        assert default_store.has_local_state()
        job = wakes.cron.get_job(made["id"])
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert chat.taken == [f"sch_{job.id}_{int(job.schedule.at_ts)}"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_restart_with_something_stored_starts_at_once(
    key: None, home: Path, chat: Chat
) -> None:
    """An upgrade, a downgrade that never opened the store, and an upgrade again: what waited
    is found at the next start."""
    first = _orch()
    await wake_receiver.start_chat_wakes(first, dict(ENTRY), lazy=True)
    chat.answer = NotNow("the session runs a turn")
    made = await first._wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    job = first._wakes.cron.get_job(made["id"])
    job.timeout_secs = 1  # only this fire: it times out with its event stored
    await first._wakes._fire(job)
    await first._wakes.stop()
    assert chat.taken == []
    # An older build does not open the store, so it is as the first gateway left it.
    chat.answer = None
    again = _orch()
    await wake_receiver.start_chat_wakes(again, dict(ENTRY), lazy=True)
    try:
        assert again._wakes.cron is not None
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert [row["id"] for row in await again._wakes.list(CHAT)] == [made["id"]]
    finally:
        await again._wakes.stop()


@pytest.mark.asyncio
async def test_two_gateways_on_one_home_wake_the_chat_once(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    one, two = _orch(), _orch()
    await wake_receiver.start_chat_wakes(one, dict(ENTRY), lazy=True)
    made = await one._wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    await wake_receiver.start_chat_wakes(two, dict(ENTRY), lazy=True)
    try:
        job = one._wakes.cron.get_job(made["id"])
        same = two._wakes.cron.get_job(made["id"])
        assert same is not None
        await asyncio.wait_for(one._wakes._fire(job), default_timeout())
        # The second gateway's fire of the same occurrence sends the same event, which the
        # inbox already holds as taken: no second turn, and its own run ends skipped.
        same.timeout_secs = 1
        await asyncio.wait_for(two._wakes._fire(same), default_timeout())
        assert chat.taken == [f"sch_{job.id}_{int(job.schedule.at_ts)}"]
        assert same.run_skipped is True
    finally:
        await one._wakes.stop()
        await two._wakes.stop()


# ── A disk that cannot be written ──


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root")
@pytest.mark.asyncio
async def test_a_read_only_home_starts_and_only_schedules_fail(
    key: None, home: Path, chat: Chat, caplog: pytest.LogCaptureFixture
) -> None:
    home.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        orch = _orch()
        await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
        assert orch._wakes.cron is None
        with caplog.at_level("WARNING", logger="kiro_crew.scheduling.chat_wakes"):
            # A clear no for the model: nothing was stored.
            with pytest.raises(ValueError, match="Nothing was set"):
                await orch._wakes.schedule(
                    CHAT, "check", {"at_ts": time.time() + 600}, follows=True
                )
        lines = [r for r in caplog.records if r.name == "kiro_crew.scheduling.chat_wakes"]
        assert len(lines) == 1
        assert await orch._wakes.list(CHAT) == []
        await orch._wakes.stop()
    finally:
        home.chmod(stat.S_IRWXU)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root")
@pytest.mark.asyncio
async def test_a_read_only_store_starts_with_what_waits_and_one_line(
    key: None, home: Path, chat: Chat, caplog: pytest.LogCaptureFixture
) -> None:
    """Folders that cannot be written: the engine still reads its jobs, the waiting
    schedule is listed, and the one thing it cannot do, reclaim, is one log line."""
    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    made = await orch._wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    await orch._wakes.stop()
    store = chat_wakes.store_dir()
    for path in [store, *store.rglob("*")]:
        if path.is_dir():
            path.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        later = _orch()
        with caplog.at_level("WARNING", logger="kiro_crew.scheduling.chat_wakes"):
            await wake_receiver.start_chat_wakes(later, dict(ENTRY), lazy=True)
        started = later.dashboard_state._wakes
        try:
            assert started.cron is not None
            assert [row["id"] for row in await started.list(CHAT)] == [made["id"]]
        finally:
            await started.stop()
        lines = [
            r.getMessage() for r in caplog.records if r.name == "kiro_crew.scheduling.chat_wakes"
        ]
        assert lines == ["chat wakes: could not reclaim the inboxes of gone chats"]
    finally:
        for path in [store, *store.rglob("*")]:
            if path.is_dir():
                path.chmod(stat.S_IRWXU)


@pytest.mark.asyncio
@pytest.mark.parametrize("no_crons", [False, True])
async def test_a_gateway_started_with_no_crons_starts_no_schedules(
    home: Path, monkeypatch: pytest.MonkeyPatch, no_crons: bool
) -> None:
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    started: list[Any] = []

    async def start(orch: Any, entry: Any, *, lazy: bool = False) -> None:
        started.append((entry, lazy))

    monkeypatch.setattr(wake_receiver, "start_chat_wakes", start)
    orch = _make_orchestrator(no_crons=no_crons)
    orch.sessions = _mock_sessions()
    await orch._start_channel_transports(descriptors=())
    await orch._stop_services_and_sessions()
    assert started == ([] if no_crons else [(dict(ENTRY), True)])


# ── A setting that is not an inbox, a full disk, a first schedule during shutdown ──


@pytest.mark.parametrize("value", ["https://inbox.example", 7, ["path"], None])
def test_a_wakes_setting_that_is_not_an_object_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    from kiro_crew.config.sections_channels import build_channel_servers_config

    monkeypatch.delenv(default_store.OFF_ENV, raising=False)
    kept = build_channel_servers_config({"wakes": value}).wakes
    assert kept == value
    entry = default_store.effective_entry(kept)
    assert entry == value
    assert chat_wakes.entry_error(entry)


@pytest.mark.asyncio
async def test_a_full_disk_at_the_first_schedule_sets_nothing_and_starts_nothing(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    def full(*_a: Any, **_k: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    wakes = orch._wakes
    monkeypatch.setattr(wakes, "_open", full)
    try:
        with pytest.raises(ValueError, match="Nothing was set"):
            await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        assert wakes.cron is None and wakes.reader._find is None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_first_schedule_during_shutdown_leaves_nothing_running(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    wakes = orch._wakes
    engine_start = wakes._start_engine
    exits: list[asyncio.Task[None]] = []

    async def start_while_stopping() -> None:
        exits.append(asyncio.create_task(wakes.stop()))  # the gateway's exit, meanwhile
        await async_wait_until(lambda: wakes._stopping)
        await engine_start()

    monkeypatch.setattr(wakes, "_start_engine", start_while_stopping)
    with pytest.raises(ValueError, match="stopping"):
        await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    await asyncio.wait_for(exits[0], default_timeout())
    assert wakes.reader._find is not None and wakes.reader._find.done()
    assert not wakes.cron.list_jobs()


@pytest.mark.asyncio
async def test_a_schedule_that_waits_for_the_lock_while_the_gateway_stops_sets_nothing(
    key: None, home: Path, chat: Chat
) -> None:
    """Two first schedules: the second waits for the job lock while the gateway stops."""
    orch = _orch()
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    wakes = orch._wakes
    await wakes.schedule(CHAT, "first", {"at_ts": time.time() + 600}, follows=True)
    async with wakes._lock:
        second = asyncio.create_task(
            wakes.schedule(CHAT, "second", {"at_ts": time.time() + 600}, follows=True)
        )
        stopping = asyncio.create_task(wakes.stop())
        await async_wait_until(lambda: wakes._stopping)
    with pytest.raises(ValueError, match="stopping"):
        await asyncio.wait_for(second, default_timeout())
    await asyncio.wait_for(stopping, default_timeout())
    assert [job.message for job in wakes.cron.list_jobs()] == ["first"]


@pytest.mark.asyncio
async def test_a_null_setting_is_refused_with_one_line_at_the_start(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    orch = _orch()
    with caplog.at_level("WARNING", logger="kiro_crew.channel_host.wake_receiver"):
        await wake_receiver.start_chat_wakes(orch, default_store.effective_entry(None), lazy=False)
    assert getattr(orch.dashboard_state, "_wakes", None) is None
    lines = [
        r.getMessage() for r in caplog.records if r.name == "kiro_crew.channel_host.wake_receiver"
    ]
    assert len(lines) == 1 and "schedules are off" in lines[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wakes", "off", "started"),
    [(None, "", [(None, False)]), ({}, "0", []), ({}, "", [(dict(ENTRY), True)])],
)
async def test_the_gateway_start_passes_a_null_setting_on_and_honours_the_switch(
    home: Path, monkeypatch: pytest.MonkeyPatch, wakes: Any, off: str, started: list[Any]
) -> None:
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    seen: list[Any] = []

    async def start(orch: Any, entry: Any, *, lazy: bool = False) -> None:
        seen.append((entry, lazy))

    monkeypatch.setattr(wake_receiver, "start_chat_wakes", start)
    if off:
        monkeypatch.setenv(default_store.OFF_ENV, off)
    orch = _make_orchestrator()
    orch.sessions = _mock_sessions()
    orch._cfg.channel_servers.wakes = wakes
    await orch._start_channel_transports(descriptors=())
    await orch._stop_services_and_sessions()
    assert seen == started


def test_the_listing_asks_the_default_what_the_gateway_asks(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for locked in (False, True):
        monkeypatch.setattr("kiro_crew.edition_locks.locked_off", lambda locked=locked: locked)
        assert catalog._store_is_set() is (not chat_wakes.entry_error(dict(ENTRY)))
