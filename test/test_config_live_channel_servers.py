"""The channel servers, the auto event lists and the inboxes apply with no restart.

A saved ``channel_servers.servers`` reaches the running host off the watcher's cycle, the
two auto event lists reach the running supervisor's next pass, and ``inboxes`` serves the
saved entries in place of what ran (:mod:`kiro_crew.channel_host.live_apply`). Before the
gateway's boot has started them, or while the section reads discarded, a change waits
for the watcher's retry.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import auto_boot, boot, inbox_worker
from kiro_crew.channel_host import live_apply as apply
from kiro_crew.config.live import ConfigChange, ConfigDeferred
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

_SUBSCRIPTION = GatewayOrchestrator._CHANNEL_SERVERS_SUBSCRIPTION


def _change(new: KiroCrewConfig, *paths: str) -> ConfigChange:
    return ConfigChange(old=KiroCrewConfig(), new=new, changed=frozenset(paths))


def _orch(*, started: bool = True) -> Any:
    return SimpleNamespace(
        _channel_servers_started=started,
        _background_tasks=set(),
        _channel_host_task=None,
        _inbox_tasks=[],
        _auto_events_task=None,
        _auto_events_supervisor=None,
    )


def _inbox(address: str) -> dict[str, str]:
    return {"session": "s1", "address": address, "path": "inbox.db", "account": "a1"}


async def _parked() -> None:
    await asyncio.Event().wait()


def test_the_four_settings_are_live_and_the_wakes_and_webhook_inbox_are_not() -> None:
    for path in apply.PATHS:
        assert not requires_restart(path), path
    assert requires_restart("channel_servers.wakes")
    assert requires_restart("channel_servers.webhook_inbox")


def test_the_gateway_subscribes_the_four_settings() -> None:
    fake = SimpleNamespace(
        **{
            name: (lambda change: None)
            for name in (
                "_on_session_environment_config_change",
                "_on_channel_config_change",
                "_on_slack_config_change",
                "_on_default_agent_config_change",
                "_on_mcp_subscription_config_change",
                "_on_channel_servers_config_change",
            )
        },
        _SLACK_APPLIER_PREFIXES=GatewayOrchestrator._SLACK_APPLIER_PREFIXES,
        _CHANNEL_SERVERS_SUBSCRIPTION=_SUBSCRIPTION,
        _MCP_SUBSCRIPTIONS_SUBSCRIPTION=GatewayOrchestrator._MCP_SUBSCRIPTIONS_SUBSCRIPTION,
        _approval_mode=None,
        _no_dashboard=False,
    )
    GatewayOrchestrator._register_config_appliers(fake)  # type: ignore[arg-type]
    try:
        (sub,) = [s for s in fake._config_subs if s.name == _SUBSCRIPTION]
        assert sub.prefixes == apply.PATHS
    finally:
        for sub in fake._config_subs:
            sub.cancel()


def test_registering_the_appliers_loads_neither_applier_module(tmp_path: Path) -> None:
    """A gateway start registers both appliers; each module loads only on a change."""
    script = textwrap.dedent("""
        import sys
        from types import SimpleNamespace
        from kiro_crew.slack.gateway import GatewayOrchestrator

        fake = SimpleNamespace(
            **{name: (lambda change: None) for name in sys.argv[1:]},
            _SLACK_APPLIER_PREFIXES=GatewayOrchestrator._SLACK_APPLIER_PREFIXES,
            _CHANNEL_SERVERS_SUBSCRIPTION=GatewayOrchestrator._CHANNEL_SERVERS_SUBSCRIPTION,
            _MCP_SUBSCRIPTIONS_SUBSCRIPTION=GatewayOrchestrator._MCP_SUBSCRIPTIONS_SUBSCRIPTION,
            _approval_mode=None,
            _no_dashboard=False,
        )
        GatewayOrchestrator._register_config_appliers(fake)
        loaded = [
            m
            for m in (
                "kiro_crew.channel_host.live_apply",
                "kiro_crew.dashboard.mcp_subscription_switches",
            )
            if m in sys.modules
        ]
        assert loaded == [], loaded
        print("ok")
        """)
    callbacks = (
        "_on_session_environment_config_change",
        "_on_channel_config_change",
        "_on_slack_config_change",
        "_on_default_agent_config_change",
        "_on_mcp_subscription_config_change",
        "_on_channel_servers_config_change",
    )
    result = subprocess.run(
        [sys.executable, "-c", script, *callbacks],
        capture_output=True,
        timeout=default_timeout(),
        cwd=str(tmp_path),
        **UTF8_TEXT,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("ok")


@pytest.mark.asyncio
async def test_a_change_before_the_boot_started_the_channel_servers_waits_for_the_retry() -> None:
    cfg = KiroCrewConfig()
    cfg.channel_servers.inboxes = {"one": _inbox("addr-1")}
    orch = _orch(started=False)
    with pytest.raises(ConfigDeferred) as caught:
        await apply.apply_channel_servers(
            orch, _change(cfg, apply.INBOXES), subscription=_SUBSCRIPTION
        )
    assert caught.value.paths == {apply.INBOXES}
    assert orch._inbox_tasks == []


@pytest.mark.asyncio
async def test_a_discarded_section_defers_and_keeps_what_runs() -> None:
    running = asyncio.create_task(_parked())
    orch = _orch()
    orch._inbox_tasks = [running]
    cfg = KiroCrewConfig(_degraded_sections=frozenset({"channel_servers"}))
    try:
        with pytest.raises(ConfigDeferred):
            await apply.apply_channel_servers(
                orch, _change(cfg, apply.INBOXES), subscription=_SUBSCRIPTION
            )
        assert orch._inbox_tasks == [running] and not running.done()
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.asyncio
async def test_saved_inboxes_are_served_in_place_of_the_ones_that_ran(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served: list[str] = []
    both = asyncio.Event()

    async def serve(orch: Any, name: str, entry: dict[str, Any]) -> None:
        served.append(name)
        if len(served) == 2:
            both.set()
        await _parked()

    monkeypatch.setattr(inbox_worker, "_serve", serve)
    old = asyncio.create_task(_parked())
    orch = _orch()
    orch._inbox_tasks = [old]
    cfg = KiroCrewConfig()
    cfg.channel_servers.inboxes = {"one": _inbox("addr-1"), "two": _inbox("addr-2")}
    await apply.apply_channel_servers(
        orch, _change(cfg, f"{apply.INBOXES}.two"), subscription=_SUBSCRIPTION
    )
    try:
        assert old.cancelled()
        assert [t.get_name() for t in orch._inbox_tasks] == ["inbox-one", "inbox-two"]
        await asyncio.wait_for(both.wait(), default_timeout())
        assert served == ["one", "two"]
        # Emptied: every pump stops and none starts.
        tasks = list(orch._inbox_tasks)
        await apply.apply_channel_servers(
            orch, _change(KiroCrewConfig(), apply.INBOXES), subscription=_SUBSCRIPTION
        )
        assert orch._inbox_tasks == [] and all(t.cancelled() for t in tasks)
    finally:
        await inbox_worker.stop_inboxes(orch)


@pytest.mark.asyncio
async def test_saved_auto_event_lists_reach_the_running_supervisor(tmp_path: Path) -> None:
    orch = _orch()
    supervisor = auto_boot.AutoEvents(orch, {}, ["old"], tmp_path)
    orch._auto_events_supervisor = supervisor
    orch._auto_events_task = asyncio.create_task(_parked())
    cfg = KiroCrewConfig()
    cfg.channel_servers.auto_event_subscriptions = {"files": [{"name": "changes"}]}
    cfg.channel_servers.auto_event_sessions = ["s1", "s2"]
    try:
        await apply.apply_channel_servers(
            orch, _change(cfg, apply.AUTO_SESSIONS), subscription=_SUBSCRIPTION
        )
        assert supervisor.sessions == ["s1", "s2"]
        assert [s.name for s in supervisor.subscriptions["files"]] == ["changes"]
    finally:
        orch._auto_events_task.cancel()
        await asyncio.gather(orch._auto_events_task, return_exceptions=True)


def test_with_no_supervisor_running_the_lists_wait_for_the_next_start() -> None:
    assert not auto_boot.apply_auto_events(_orch(), KiroCrewConfig().channel_servers)


@pytest.mark.asyncio
async def test_saved_servers_apply_off_the_watchers_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    release = asyncio.Event()
    calls: list[tuple[str, ...]] = []

    async def apply_config(restart: Any = ()) -> list[str]:
        calls.append(tuple(restart))
        await release.wait()
        return ["slack"]

    monkeypatch.setattr(boot, "apply_config", apply_config)
    orch = _orch()
    await apply.apply_channel_servers(
        orch, _change(KiroCrewConfig(), f"{apply.SERVERS}.slack"), subscription=_SUBSCRIPTION
    )
    (task,) = orch._background_tasks
    assert not task.done()
    release.set()
    await asyncio.wait_for(task, default_timeout())
    assert calls == [()]
    assert not orch._background_tasks


@pytest.mark.asyncio
async def test_over_the_relay_a_servers_change_says_to_restart(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(boot, "_apply", None)
    orch = _orch()
    orch._channel_host_task = asyncio.create_task(_parked())
    try:
        with caplog.at_level(logging.WARNING, logger=boot.logger.name):
            assert await boot.apply_saved_servers(orch) is None
        assert "restart Kiro Crew to apply it" in caplog.text
    finally:
        orch._channel_host_task.cancel()
        await asyncio.gather(orch._channel_host_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_with_no_host_a_servers_change_applies_nothing_and_says_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(boot, "_apply", None)
    with caplog.at_level(logging.WARNING, logger=boot.logger.name):
        assert await boot.apply_saved_servers(_orch()) is None
    assert "restart" not in caplog.text


@pytest.mark.asyncio
async def test_a_failed_servers_apply_is_logged_and_keeps_what_runs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def apply_config(restart: Any = ()) -> list[str]:
        raise OSError("the config was not read whole; nothing was applied")

    monkeypatch.setattr(boot, "apply_config", apply_config)
    orch = _orch()
    with caplog.at_level(logging.WARNING, logger=apply.logger.name):
        await apply.apply_channel_servers(
            orch, _change(KiroCrewConfig(), apply.SERVERS), subscription=_SUBSCRIPTION
        )
        (task,) = orch._background_tasks
        await asyncio.wait_for(task, default_timeout())
    assert "were not applied" in caplog.text


@pytest.mark.asyncio
async def test_a_failed_servers_apply_is_delivered_again_on_the_next_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The document is the one adopted and diffs empty, so only a retry applies it."""
    from kiro_crew.config import live

    async def apply_config(restart: Any = ()) -> list[str]:
        raise OSError("the config was not read whole; nothing was applied")

    watcher = live.ConfigWatch(poll_interval_secs=0.05)
    monkeypatch.setattr(live, "_WATCH", watcher)
    sub = watcher.subscribe(apply.SERVERS, callback=lambda change: None, name=_SUBSCRIPTION)
    monkeypatch.setattr(boot, "apply_config", apply_config)
    orch = _orch()
    path = f"{apply.SERVERS}.slack"
    await apply.apply_channel_servers(
        orch, _change(KiroCrewConfig(), path), subscription=_SUBSCRIPTION
    )
    (task,) = orch._background_tasks
    await asyncio.wait_for(task, default_timeout())
    assert watcher._stale[id(sub)] == (sub, frozenset({path}))


@pytest.mark.asyncio
async def test_a_servers_retry_asked_for_while_the_inboxes_apply_outlives_its_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save of a server and an inbox: the servers task fails while the inbox apply
    is still awaited, and the apply then returns. The retry the task asked for stays."""
    from kiro_crew.config import live

    async def apply_config(restart: Any = ()) -> list[str]:
        raise OSError("the config was not read whole; nothing was applied")

    async def apply_inboxes(orch: Any, inboxes: Any) -> None:
        (task,) = orch._background_tasks
        await asyncio.wait_for(task, default_timeout())

    watcher = live.ConfigWatch(poll_interval_secs=0.05)
    monkeypatch.setattr(live, "_WATCH", watcher)
    monkeypatch.setattr(boot, "apply_config", apply_config)
    monkeypatch.setattr(inbox_worker, "apply_inboxes", apply_inboxes)
    orch = _orch()

    def applier(change: ConfigChange) -> Any:
        return apply.apply_channel_servers(orch, change, subscription=_SUBSCRIPTION)

    sub = watcher.subscribe(*apply.PATHS, callback=applier, name=_SUBSCRIPTION)
    cfg = KiroCrewConfig()
    cfg.channel_servers.inboxes = {"one": _inbox("addr-1")}
    server = f"{apply.SERVERS}.slack"
    await watcher._apply_one(sub, _change(cfg, server, apply.INBOXES))
    assert watcher._stale[id(sub)] == (sub, frozenset({server}))
