"""One answer to "does the chat inbox start on this gateway, and with which entry".

``default_store.inbox`` and ``default_store.events_inbox`` decide it; the gateway's start,
both Event service sinks and the tool listing ask them; the schedule route reads what the
start made (``test_schedule_wakes_route.py``). Every case of
the setting (empty, a usable entry, one this build cannot use) x ``--no-crons`` x
``KIROCREW_SCHEDULES`` is read through each of them, for each event switch's sink.
"""

from __future__ import annotations

import itertools
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import wake_receiver
from kiro_crew.dashboard import mcp_event_sink
from kiro_crew.dashboard import resource_event_sink as resource_sink
from kiro_crew.mcp_tools.catalog import automation as catalog
from kiro_crew.scheduling import default_store

USABLE = {"path": "wakes.db", "account": "crew"}
UNUSABLE = {"path": "wakes.db"}
ENTRIES = {"none": {}, "set": USABLE, "unusable": UNUSABLE}
CASES = list(itertools.product(ENTRIES, (False, True), (False, True)))


def _starts(entry: str, no_crons: bool, off: bool) -> tuple[Any, bool] | None:
    """What the chat inbox starts with, by the rules: the switch stops every entry;
    --no-crons holds back only the local default; any set value starts, to be refused by
    name when this build cannot use it."""
    if off:
        return None
    if entry == "none":
        return None if no_crons else (default_store.DEFAULT_ENTRY, True)
    return (ENTRIES[entry], False)


def _events(entry: str, no_crons: bool, off: bool) -> bool:
    """Whether the Event service sinks send through the chat inbox: only a usable entry the
    setting names, and never with the switch off. Empty is the direct path, as on main."""
    return entry == "set" and not off


@pytest.fixture
def switch(monkeypatch: pytest.MonkeyPatch) -> Any:
    def set_off(off: bool) -> None:
        if off:
            monkeypatch.setenv(default_store.OFF_ENV, "0")
        else:
            monkeypatch.delenv(default_store.OFF_ENV, raising=False)

    return set_off


@pytest.mark.parametrize(("entry", "no_crons", "off"), CASES)
def test_the_answer(switch: Any, entry: str, no_crons: bool, off: bool) -> None:
    switch(off)
    found = default_store.inbox(dict(ENTRIES[entry]), no_crons=no_crons)
    assert (None if found is None else (found.entry, found.lazy)) == _starts(entry, no_crons, off)
    events = default_store.events_inbox(dict(ENTRIES[entry]), no_crons=no_crons)
    assert (events == USABLE) is _events(entry, no_crons, off)
    assert events is None or events == USABLE


@pytest.mark.asyncio
@pytest.mark.parametrize(("entry", "no_crons", "off"), CASES)
async def test_the_gateway_start_asks_it(
    switch: Any, monkeypatch: pytest.MonkeyPatch, entry: str, no_crons: bool, off: bool
) -> None:
    from slack_gateway_helpers import _make_orchestrator, _mock_sessions

    switch(off)
    seen: list[Any] = []

    async def start(orch: Any, given: Any, *, lazy: bool = False) -> None:
        seen.append((given, lazy))

    monkeypatch.setattr(wake_receiver, "start_chat_wakes", start)
    orch = _make_orchestrator(no_crons=no_crons)
    orch.sessions = _mock_sessions()
    orch._cfg.channel_servers.wakes = dict(ENTRIES[entry])
    await orch._start_channel_transports(descriptors=())
    await orch._stop_services_and_sessions()
    expected = _starts(entry, no_crons, off)
    assert seen == ([] if expected is None else [expected])


def _orch(entry: str, no_crons: bool, state: Any = None) -> Any:
    cfg = SimpleNamespace(
        channel_servers=SimpleNamespace(wakes=dict(ENTRIES[entry])),
        mcp_gateway=SimpleNamespace(enabled=True),
    )
    return SimpleNamespace(
        _cfg=cfg, dashboard_state=state, _no_crons=no_crons, _background_tasks=set(), _wakes=None
    )


class _PastTheGate(Exception):
    """Raised where a sink opens the events store: the sink chose the chat inbox."""


def _stop_at_the_store(*_a: Any, **_k: Any) -> Any:
    raise _PastTheGate


def _direct(service: Any) -> Any:
    return "direct"


@pytest.mark.asyncio
@pytest.mark.parametrize(("entry", "no_crons", "off"), CASES)
async def test_the_resource_sink_asks_it(
    switch: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entry: str,
    no_crons: bool,
    off: bool,
) -> None:
    """``mcp_gateway.resource_subscriptions.event_service`` on: the events path only when the
    inbox starts with a set entry, else the direct path."""
    switch(off)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    opened: list[Any] = []
    monkeypatch.setattr(resource_sink, "LocalEvents", lambda *a: opened.append(a) or object())
    factory = await resource_sink.through_events(_orch(entry, no_crons), _direct, [])
    assert (factory is not _direct) is _events(entry, no_crons, off)
    assert bool(opened) is _events(entry, no_crons, off)


@pytest.mark.asyncio
@pytest.mark.parametrize(("entry", "no_crons", "off"), CASES)
async def test_the_mcp_sink_asks_it(
    switch: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entry: str,
    no_crons: bool,
    off: bool,
) -> None:
    """``mcp_gateway.event_subscriptions.enabled`` on: the source starts only when the inbox
    starts with a set entry, else MCP event subscriptions stay off."""
    switch(off)
    monkeypatch.setattr(mcp_event_sink, "LocalEvents", _stop_at_the_store)
    orch = _orch(entry, no_crons, SimpleNamespace(_mcp_events=None))
    if _events(entry, no_crons, off):
        with pytest.raises(_PastTheGate):
            await mcp_event_sink.start_mcp_events(
                orch, lambda: None, lambda: frozenset(), home=tmp_path
            )
    else:
        found = await mcp_event_sink.start_mcp_events(
            orch, lambda: None, lambda: frozenset(), home=tmp_path
        )
        assert found is None


@pytest.mark.parametrize(("entry", "no_crons", "off"), CASES)
def test_the_tool_listing_asks_it(
    switch: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entry: str,
    no_crons: bool,
    off: bool,
) -> None:
    """The listing cannot see the gateway's --no-crons, so it lists by the setting and the
    switch; on a --no-crons gateway with the default the route answers that it is off."""
    switch(off)
    cfg = SimpleNamespace(channel_servers=SimpleNamespace(wakes=dict(ENTRIES[entry])))
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda cls: cfg))
    monkeypatch.setattr("kiro_crew.edition_locks.locked_off", lambda: False)
    assert catalog._store_is_set() is (not off and entry != "unusable")
