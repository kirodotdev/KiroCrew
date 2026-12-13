"""A watchdog reload reaches a running sub-agent that shares its parent's runtime.

With ``agent.session_sharing`` on (the default for kiro, codex and kas) a
sub-agent's session handle lives on its run record (``SubagentInfo._shared_provider``),
outside ``SessionManager._sessions``. The reload fan-out
(``SessionManager._rebind_live_watchdogs``) must reach that handle too, or the run
keeps the windows it started with for the rest of its run. These tests use a real
``SessionManager`` and a real ``SubagentManager`` wired as the gateway wires them
(``set_child_teardown_handler``) and read back the windows each handle now holds.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from _hot_reload_helpers import change

from kiro_crew.acp import session_handle_watchdog as wd_mod
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_session import KiroCrewAgentConfig
from kiro_crew.session import SessionManager
from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("close_subagent_managers")


class _Handle:
    """The fields ``rebind_watchdog`` reads and writes, with the real method, counted."""

    def __init__(self, crew: str, cfg: KiroCrewConfig) -> None:
        settings = wd_mod._load_watchdog_settings(crew, cfg=cfg)
        self._crew_agent = crew
        self._watchdog = settings
        self._oracle = SimpleNamespace(_sample_min_secs=settings.wellness_sample_secs)
        self.rebinds = 0

    def rebind_watchdog(self, crew_agent: str, settings=None) -> None:
        self.rebinds += 1
        wd_mod.rebind_watchdog(self, crew_agent, settings)


def _wired(boot: KiroCrewConfig) -> tuple[SessionManager, SubagentManager]:
    with patch("kiro_crew.session.default_project_dir", return_value="/ws"):
        sessions = SessionManager(boot, provider_factory=MagicMock())
    runs = SubagentManager(sessions=sessions, ctx_builder=MagicMock())
    runs._fire_event = AsyncMock()
    runs._on_done = AsyncMock()
    # The gateway's wiring: the run manager is the parent-end teardown handler.
    sessions.set_child_teardown_handler(runs)
    return sessions, runs


def _run(runs: SubagentManager, run_id: str, provider: object, *, sharing: bool = True):
    info = SubagentInfo(id=run_id, task="build", agent="")
    info._session_sharing = sharing
    info._shared_provider = provider
    runs._agents[info.id] = info
    return info


def _raised_windows() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.watchdog.tool_stall_suspect_secs = 10800.0
    cfg.watchdog.stale_window_secs = 300.0
    return cfg


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 3])
async def test_a_watchdog_reload_rebinds_each_running_shared_run_once(count: int) -> None:
    boot = KiroCrewConfig()
    sessions, runs = _wired(boot)
    handles = [_Handle("", boot) for _ in range(count)]
    for i, handle in enumerate(handles):
        _run(runs, f"agent{i:03d}", SimpleNamespace(_handle=handle))
    finished, reaped = _Handle("", boot), _Handle("", boot)
    _run(runs, "agent-done", SimpleNamespace(_handle=finished)).done = True
    _run(runs, "agent-reaped", SimpleNamespace(_handle=reaped)).reaped = True

    new = _raised_windows()
    live.watch().prime(new)
    # Through the process watcher, as a config.json write reaches every applier.
    await live.watch()._dispatch(
        change(new, "watchdog.tool_stall_suspect_secs", "watchdog.stale_window_secs", old=boot)
    )

    assert [h.rebinds for h in handles] == [1] * count
    assert [h._watchdog.tool_stall_suspect_secs for h in handles] == [10800.0] * count
    assert [h._watchdog.stale_window_secs for h in handles] == [300.0] * count
    assert (finished.rebinds, reaped.rebinds) == (0, 0)
    assert finished._watchdog.tool_stall_suspect_secs == boot.watchdog.tool_stall_suspect_secs


@pytest.mark.asyncio
async def test_registry_handles_still_rebind_and_a_handle_reachable_twice_rebinds_once() -> None:
    boot = KiroCrewConfig()
    sessions, runs = _wired(boot)
    chat, dedicated, both = _Handle("", boot), _Handle("", boot), _Handle("", boot)
    sessions._sessions["dashboard:1"] = SimpleNamespace(provider=SimpleNamespace(_handle=chat))
    # A dedicated (non-shared) sub-agent is in the registry, its run shares nothing.
    sessions._sessions["subagent:ded"] = SimpleNamespace(
        provider=SimpleNamespace(_handle=dedicated)
    )
    _run(runs, "ded", None, sharing=False)
    shared_provider = SimpleNamespace(_handle=both)
    sessions._sessions["subagent:both"] = SimpleNamespace(provider=shared_provider)
    _run(runs, "both", shared_provider)
    # A sharing run whose provider is not bound yet has nothing to rebind.
    _run(runs, "unbound", None)

    await sessions._on_config_change(change(_raised_windows(), "watchdog.stale_window_secs"))

    assert (chat.rebinds, dedicated.rebinds, both.rebinds) == (1, 1, 1)
    assert both._watchdog.stale_window_secs == 300.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["agent.chat_turn_timeout_secs", "agents.reviewer.watchdog_tool_stall_suspect_secs"]
)
async def test_the_ceiling_and_crew_override_reloads_reach_a_shared_run_with_its_handle_crew(
    path: str,
) -> None:
    # The loader runs for the crew identity the handle carries (on a shared
    # runtime, the one the runtime was created for), as for a registry handle.
    boot = KiroCrewConfig()
    boot.agents["reviewer"] = KiroCrewAgentConfig()
    sessions, runs = _wired(boot)
    handle = _Handle("reviewer", boot)
    _run(runs, "agent001", SimpleNamespace(_handle=handle))

    new = KiroCrewConfig()
    new.agents["reviewer"] = KiroCrewAgentConfig(watchdog_tool_stall_suspect_secs=900.0)
    await sessions._on_config_change(change(new, path))

    assert handle.rebinds == 1
    assert handle._crew_agent == "reviewer"
    # The run's own crew override, applied by the loader from the watcher's config.
    assert handle._watchdog.tool_stall_suspect_secs == 900.0
    assert handle._watchdog.agent_override is True


@pytest.mark.asyncio
async def test_a_failed_shared_run_listing_is_logged_and_the_registry_still_rebinds(
    caplog: pytest.LogCaptureFixture,
) -> None:
    boot = KiroCrewConfig()
    sessions, runs = _wired(boot)
    chat = _Handle("", boot)
    sessions._sessions["dashboard:1"] = SimpleNamespace(provider=SimpleNamespace(_handle=chat))
    caplog.set_level(logging.WARNING, logger="kiro_crew.session")

    with patch.object(SubagentManager, "running_shared_providers", side_effect=RuntimeError):
        await sessions._on_config_change(change(_raised_windows(), "watchdog.stale_window_secs"))

    assert chat.rebinds == 1
    warned = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.session" and "shared sub-agent providers" in r.getMessage()
    ]
    assert [r.levelname for r in warned] == ["WARNING"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("before", "after"), [("cancel", "wait"), ("wait", "cancel")])
async def test_an_interactive_policy_edit_reaches_a_running_shared_run(
    before: str, after: str
) -> None:
    boot = KiroCrewConfig()
    boot.agent.interactive_command_policy = before
    sessions, runs = _wired(boot)
    handle = _Handle("", boot)
    _run(runs, "agent001", SimpleNamespace(_handle=handle))

    new = KiroCrewConfig()
    new.agent.interactive_command_policy = after
    await sessions._on_config_change(change(new, "agent.interactive_command_policy", old=boot))

    assert handle.rebinds == 1
    assert handle._watchdog.interactive_command_policy == after
