"""``channel_servers.webhook_wake_inbox`` through the real route, chat, wake inbox and reader.

Real ``POST /api/hooks/send`` (``webhook_connection_helpers``), real chat wakes on a local
store, and the real Receiver; only the agent process is scripted.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import pytest_asyncio
from webhook_connection_helpers import desk_fixture, injected, wired_fixture

from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard import webhook_wake_inbox, webhook_wake_inbox_boot
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.scheduling.chat_wakes import conversation_of
from kiro_crew.scheduling.default_store import DEFAULT_ENTRY
from kiro_crew.testing.wait import async_wait_until

__all__ = ["desk_fixture", "wired_fixture"]

SECRET = "build-8 of payments-api failed"


@pytest.fixture(autouse=True)
def _key(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32
    )


def config_with(**channel_servers):
    """A config as the loader builds it from a saved ``channel_servers`` section."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_channels import build_channel_servers_config

    cfg = KiroCrewConfig()
    cfg.channel_servers = build_channel_servers_config(channel_servers)
    return cfg


@pytest_asyncio.fixture(name="wakes")
async def wakes_fixture(desk):
    orch = SimpleNamespace(dashboard_state=desk.state)
    wakes = build(orch, dict(DEFAULT_ENTRY))
    await wakes.start()
    orch._wakes = wakes
    # Turned on as an owner turns it on: the saved key, read by the real config loader.
    await webhook_wake_inbox_boot.start(
        orch, config_with(webhook_inbox=True, webhook_wake_inbox=True)
    )
    yield wakes
    await webhook_wake_inbox.stop_webhook_wake_inbox()
    await wakes.stop()


def texts() -> int:
    inbox = webhook_wake_inbox.running()
    assert inbox is not None
    with inbox._texts._connect() as db:
        return int(db.execute("SELECT COUNT(*) FROM texts").fetchone()[0])


def waiting(wakes) -> int:
    port = wakes._open()
    assert isinstance(port._store, SqliteStore)
    with port._store.transaction(write=False) as db:
        return int(db.execute("SELECT COUNT(*) FROM delivery WHERE done IS NULL").fetchone()[0])


async def saved_chat(desk):
    slot = desk.open_chat()
    await desk.say(slot, "hello")
    await desk.quiet(slot)
    desk.state.flush_slot_now(slot)
    assert conversation_of(slot) is not None
    return slot


@pytest.mark.asyncio
async def test_an_idle_chat_starts_at_once_and_the_row_and_text_go(desk, wakes):
    slot = await saved_chat(desk)
    made = await desk.connect()
    assert (await desk.send(made["token"], SECRET)) == (202, {"ok": True, "status": "started"})
    await desk.quiet(slot)
    (row,) = injected(slot)
    assert SECRET in row["content"] and "the user did not type it" in row["content"]
    assert row["meta"][DELIVERY_ID_META_KEY].startswith("whk_")
    await async_wait_until(lambda: waiting(wakes) == 0 and texts() == 0)
    assert sum(SECRET in prompt for prompt in desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_a_busy_chat_queues_a_card_kept_on_disk_and_runs_it_once(desk, wakes):
    slot = await saved_chat(desk)
    made = await desk.connect()
    desk.agent.hold = True
    await desk.say(slot, "a long job")
    await async_wait_until(lambda: slot.running)
    assert (await desk.send(made["token"], SECRET)) == (202, {"ok": True, "status": "queued"})
    cards = [e for e in slot._queue if DELIVERY_ID_META_KEY in (e.get("meta") or {})]
    assert len(cards) == 1
    assert waiting(wakes) == 1 and texts() == 1
    desk.agent.release.set()
    await desk.quiet(slot)
    await async_wait_until(lambda: waiting(wakes) == 0 and texts() == 0)
    assert sum(SECRET in prompt for prompt in desk.agent.prompts) == 1


@pytest.mark.asyncio
async def test_two_messages_for_a_busy_chat_get_two_cards_and_run_once_each(desk, wakes):
    slot = await saved_chat(desk)
    made = await desk.connect()
    desk.agent.hold = True
    await desk.say(slot, "a long job")
    await async_wait_until(lambda: slot.running)
    for text in ("build-8 failed", "build-9 failed"):
        assert (await desk.send(made["token"], text))[1]["status"] == "queued"
    cards = [e for e in slot._queue if DELIVERY_ID_META_KEY in (e.get("meta") or {})]
    assert len(cards) == 2
    desk.agent.release.set()
    await desk.quiet(slot)
    await async_wait_until(lambda: waiting(wakes) == 0 and texts() == 0)
    # A later turn's prompt may replay the chat's history: count the turns each one ran.
    for text in ("build-8 failed", "build-9 failed"):
        ran = [p for p in desk.agent.prompts if p.endswith(f"{text}\n[End of webhook message]")]
        assert len(ran) == 1


@pytest.mark.asyncio
async def test_a_cancelled_card_never_runs_and_its_text_goes(desk, wakes):
    slot = await saved_chat(desk)
    made = await desk.connect()
    desk.agent.hold = True
    await desk.say(slot, "a long job")
    await async_wait_until(lambda: slot.running)
    assert (await desk.send(made["token"], SECRET))[1]["status"] == "queued"
    (card,) = [e for e in slot._queue if DELIVERY_ID_META_KEY in (e.get("meta") or {})]
    resp = await desk.client.delete(f"/api/chat/slots/{slot.key}/queue/{card['id']}")
    assert resp.status == 200, await resp.text()
    desk.agent.release.set()
    await desk.quiet(slot)
    await async_wait_until(lambda: waiting(wakes) == 0 and texts() == 0)
    assert not any(SECRET in prompt for prompt in desk.agent.prompts)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after",
    [
        {"webhook_inbox": True, "webhook_wake_inbox": True},
        {"webhook_inbox": True, "webhook_wake_inbox": False},
        {"webhook_inbox": False, "webhook_wake_inbox": True},
    ],
    ids=["on", "turned-off", "parent-turned-off"],
)
async def test_a_message_waiting_at_a_restart_runs_once_after_it(desk, wakes, after):
    """The gateway dies while a busy chat's message waits: the queue in memory is gone, the
    row and its text are on disk, and the next life runs it once, also with the setting or
    the switch it sits under turned off in between."""
    slot = await saved_chat(desk)
    made = await desk.connect()
    desk.agent.hold = True
    await desk.say(slot, "a long job")
    await async_wait_until(lambda: slot.running)
    assert (await desk.send(made["token"], SECRET))[1]["status"] == "queued"
    # The death: this life's readers stop, its queue is gone, the turn ends.
    await webhook_wake_inbox.stop_webhook_wake_inbox()
    await wakes.stop()
    slot._queue.clear()
    desk.agent.release.set()
    await desk.quiet(slot)
    assert not any(SECRET in prompt for prompt in desk.agent.prompts)
    # Time passes past every lease the dead life held, as the store's clock would.
    with wakes._open()._store.transaction() as db:
        db.execute("UPDATE delivery SET until=0 WHERE done IS NULL")
    # The next life.
    orch = SimpleNamespace(dashboard_state=desk.state)
    again = build(orch, dict(DEFAULT_ENTRY))
    orch._wakes = again
    await again.start()
    await webhook_wake_inbox_boot.start(orch, config_with(**after))
    found = webhook_wake_inbox.running()
    assert found is not None and found.sending is (
        after == {"webhook_inbox": True, "webhook_wake_inbox": True}
    )
    try:
        await async_wait_until(lambda: any(SECRET in prompt for prompt in desk.agent.prompts))
        await desk.quiet(slot)
        await async_wait_until(lambda: waiting(again) == 0 and texts() == 0)
        assert sum(SECRET in prompt for prompt in desk.agent.prompts) == 1
    finally:
        await webhook_wake_inbox.stop_webhook_wake_inbox()
        await again.stop()


@pytest.mark.asyncio
async def test_an_unsaved_tab_starts_when_idle_and_refuses_when_busy(desk, wakes, monkeypatch):
    """A tab with nothing saved has no inbox address: idle, the message starts at once
    and nothing waits; busy, it is refused rather than held in memory only."""
    slot = desk.open_chat()
    assert conversation_of(slot) is None
    made = await desk.connect()
    assert (await desk.send(made["token"], SECRET))[1]["status"] == "started"
    await desk.quiet(slot)
    assert waiting(wakes) == 0 and texts() == 0
    other = desk.open_chat("chat-2")
    made = await desk.connect(target_id="chat-2")
    # Its first turn runs and nothing of it is saved yet.
    with monkeypatch.context() as patch:
        patch.setattr(type(other), "running", property(lambda s: s.key == "chat-2"))
        status, body = await desk.send(made["token"], SECRET)
    assert (status, body["code"]) == (503, "try_again") and conversation_of(other) is None


@pytest.mark.asyncio
async def test_with_the_setting_off_an_unsaved_busy_tab_answers_as_today(desk, wakes, monkeypatch):
    """The 503 for a busy tab with nothing saved is the switch's: off, the same send is
    queued as it is today, and nothing is written."""
    # Off, as the loader reads a saved false: the reader side runs, the writer does not.
    await webhook_wake_inbox.stop_webhook_wake_inbox()
    await webhook_wake_inbox_boot.start(
        SimpleNamespace(dashboard_state=desk.state, _wakes=wakes),
        config_with(webhook_wake_inbox=False),
    )
    assert webhook_wake_inbox.running() is None or not webhook_wake_inbox.running().sending
    other = desk.open_chat("chat-2")
    made = await desk.connect(target_id="chat-2")
    with monkeypatch.context() as patch:
        patch.setattr(type(other), "running", property(lambda s: s.key == "chat-2"))
        status, body = await desk.send(made["token"], SECRET)
    assert (status, body) == (202, {"ok": True, "status": "queued"})
    assert waiting(wakes) == 0
    # Its turn never ran (the busy one was a stand-in): nothing is left to drain.
    other._queue.clear()


@pytest.mark.asyncio
async def test_the_route_is_todays_when_the_setting_is_off(desk, wakes):
    webhook_wake_inbox.running().sending = False
    slot = await saved_chat(desk)
    made = await desk.connect()
    assert (await desk.send(made["token"], SECRET))[1]["status"] == "started"
    await desk.quiet(slot)
    assert waiting(wakes) == 0 and texts() == 0
