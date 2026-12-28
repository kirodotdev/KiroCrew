"""The daily resource-wake budget is a config key; 0 means no daily limit.

``mcp_gateway.resource_subscriptions.wakes_per_day`` replaces the hardcoded 48.
The dispatcher takes it as ``wakes_per_day``; 0 delivers however many wakes the
subscription already had that UTC day.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.dashboard.state import WEBHOOK_WAKE_PREFIX
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
    SubscriptionMeta,
)
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_UPDATED,
    ResourceEvent,
    ResourceSubscriptionService,
)

SESSION = "dashboard:budget-tab"
SLOT = "budget-tab"
SERVER = "fake"
URI = "crux://reviews/CR-9"
SUB_ID = "rsub_00000000000000b1"
DAY = "2026-12-20"


@pytest.fixture(autouse=True)
def _no_active_service() -> Iterator[None]:
    rs._UNRETIRED.clear()
    yield
    rs.set_active_service(None)
    rs._UNRETIRED.clear()


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.notify = MagicMock()
    return st


@pytest.fixture
def turns() -> Iterator[list[str]]:
    texts: list[str] = []

    def _run_chat(_state: Any, _slot: Any, text: str, **_kw: Any) -> MagicMock:
        texts.append(text)
        return MagicMock(name="turn-coro")

    with (
        patch("kiro_crew.dashboard.chat_runner._run_chat", _run_chat),
        patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", return_value=MagicMock()),
    ):
        yield texts


async def _service(tmp_path: Path, wakes: int) -> ResourceSubscriptionService:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    store.put(
        HolderRecord(
            session_key=SESSION,
            channel_id="",
            server=SERVER,
            register={"server_name": SERVER},
            initialize={},
            uris=[URI],
            subscriptions={
                URI: SubscriptionMeta(id=SUB_ID, instruction="Read it.", wake_day=DAY, wakes=wakes)
            },
        )
    )
    off = McpResourceSubscriptionsConfig(enabled=False)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: off
    )
    await service.start()
    rs.set_active_service(service)
    return service


async def _one_window(service: ResourceSubscriptionService, state: Any, wakes_per_day: int) -> None:
    windows: list[float] = []

    async def _no_wait(secs: float) -> None:
        # A paused wake re-arms for the next UTC day; with no real clock that would
        # loop, so a second window means the wake was paused, not delivered.
        windows.append(secs)
        if len(windows) > 1:
            raise asyncio.CancelledError

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, wakes_per_day=wakes_per_day, today=lambda: DAY, sleep=_no_wait
    )
    dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
    tasks = dispatcher.window_tasks()
    assert tasks
    await asyncio.wait_for(asyncio.gather(*tasks), 30)
    await dispatcher.close()


def test_the_config_key_defaults_to_the_old_budget() -> None:
    assert McpResourceSubscriptionsConfig().wakes_per_day == rw.WAKES_PER_DAY == 48


@pytest.mark.asyncio
async def test_zero_wakes_per_day_delivers_past_any_count(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, wakes=10_000)
    state.get_or_create_slot(SLOT)
    await _one_window(service, state, wakes_per_day=0)
    assert [t for t in turns if t.startswith(WEBHOOK_WAKE_PREFIX)]
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and meta.wakes == 10_001
    state.notify.assert_not_called()


@pytest.mark.asyncio
async def test_a_positive_budget_still_pauses_at_its_limit(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, wakes=3)
    state.get_or_create_slot(SLOT)
    await _one_window(service, state, wakes_per_day=3)
    assert not [t for t in turns if t.startswith(WEBHOOK_WAKE_PREFIX)]
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and meta.wakes == 3


def test_a_saved_budget_reaches_the_loaded_config() -> None:
    from kiro_crew.config.section_builders import _build_mcp_gateway_config

    def load(subs: dict) -> int:
        built = _build_mcp_gateway_config({"resource_subscriptions": subs})
        return built.resource_subscriptions.wakes_per_day

    assert load({"wakes_per_day": 0}) == 0
    assert load({"wakes_per_day": 200}) == 200
    assert load({}) == 48


def test_a_negative_saved_budget_keeps_the_default_limit() -> None:
    """A hand-written negative is unreadable, not 0: it must not lift the limit."""
    from kiro_crew.config.section_builders import _build_mcp_gateway_config

    def load(value: int) -> int:
        built = _build_mcp_gateway_config({"resource_subscriptions": {"wakes_per_day": value}})
        return built.resource_subscriptions.wakes_per_day

    assert load(-48) == 48
    assert load(0) == 0


def _record_at(wakes: int) -> HolderRecord:
    return HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={"server_name": SERVER},
        initialize={},
        uris=[URI],
        subscriptions={URI: SubscriptionMeta(id=SUB_ID, wake_day=DAY, wakes=wakes)},
    )


def test_the_listing_reports_the_budget_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers.resource_subscriptions import _row

    monkeypatch.setattr(rw, "utc_day", lambda: DAY)
    record = _record_at(48)
    paused = _row(record, URI, 48)
    assert paused["state"] == "paused"
    assert paused["reason"] == "daily limit of 48 wakes reached; resumes at the next UTC day"
    assert paused["wakes_today"] == 48
    assert _row(record, URI, 0)["state"] == "active"
    # An unknown budget infers no pause; the count is still shown.
    unknown = _row(record, URI, None)
    assert (unknown["state"], unknown["reason"], unknown["wakes_today"]) == ("active", "", 48)


@pytest.mark.asyncio
async def test_the_session_listing_reads_the_budget_off_the_running_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers.resource_subscriptions import rows_for

    monkeypatch.setattr(rw, "utc_day", lambda: DAY)
    service = await _service(tmp_path, wakes=5)
    # A service whose sink nobody declared a budget for infers no pause.
    assert service.wakes_per_day is None
    assert rows_for(service.records(SESSION), service.wakes_per_day)[0]["state"] == "active"
    service.wakes_per_day = 5
    assert rows_for(service.records(SESSION), service.wakes_per_day)[0]["state"] == "paused"


@pytest.mark.parametrize(("saved", "state"), [(0, "active"), (48, "active"), (3, "paused")])
def test_the_cli_listing_uses_the_saved_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: int, state: str
) -> None:
    """``kirocrew resource-subs list`` runs with no dispatcher, so it reads the config."""
    from kiro_crew import cli_resource_subs
    from kiro_crew.config.loader import KiroCrewConfig

    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    store.put(_record_at(3))
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.resource_subscriptions.wakes_per_day = saved
    monkeypatch.setattr(rw, "utc_day", lambda: DAY)
    monkeypatch.setattr(cli_resource_subs, "_store", lambda: store)
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls, *_a, **_k: cfg))
    (row,) = cli_resource_subs._rows()
    assert (row["state"], row["wakes_today"]) == (state, 3)
