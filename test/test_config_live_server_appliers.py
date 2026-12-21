"""The appliers the dashboard server registers on the live config watcher.

``_register_config_watch`` owns every applier whose holder is the dashboard; each is driven
the way the dispatcher drives a subscriber, with a hand-built ``ConfigChange``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from _hot_reload_helpers import write_config as _write
from config_live_helpers import (  # noqa: F401 -- fixtures are used by name
    cfg_file_fixture,
)

from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.testing.wait import await_until

# ── the dashboard server's own appliers ───────────────────────────────────


class TestServerAppliers:
    """``_register_config_watch`` owns the appliers whose holder is the dashboard.

    They are driven the way a dispatcher's subscriber actually is -- a hand-built
    :class:`ConfigChange` handed straight to the registered callback -- so the test
    covers the applier's own decision (does it fire, what does it push) without
    booting an aiohttp server.
    """

    def _register(self, state) -> dict[str, Any]:
        from aiohttp import web

        from kiro_crew.dashboard.server import _register_config_watch

        app = web.Application()
        state.set_dynamic_cards_enabled = MagicMock()
        _register_config_watch(app, state, None)
        return {s.name: s for s in app["config_watch_subscriptions"]}

    def _cfg(self, **agent_kw) -> KiroCrewConfig:
        cfg = KiroCrewConfig()
        for key, value in agent_kw.items():
            setattr(cfg.agent, key, value)
        return cfg

    def test_the_dashboard_registers_no_applier_for_owner_bound_leaves(self) -> None:
        """The workflow ceiling and the channel caps are bound by their OWNERS'
        constructors (``live.bind``), so the dashboard registers nothing for them."""
        subs = self._register(SimpleNamespace(workflow_service=None, channel_manager=None))
        # `dashboard.channels_enabled` rides `dashboard.sidebar_switches`, an applier that
        # only pushes a refresh frame; no owner binds it, and no name below says "channel".
        assert not any("workflow_run_timeout" in n or "channel" in n for n in subs)

    @pytest.mark.asyncio
    async def test_browser_settings_written_outside_the_dashboard_push_a_refresh(self) -> None:
        """Settings -> Browser and the Preview tab read `dashboard.browser_local_origins`
        and `browser.*` through the dashboard's config query; an edit to config.json
        reaches an open tab only through a `refresh` frame, which this applier pushes."""
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        subs = self._register(state)
        apply = subs["browser.settings"].callback()
        assert apply is not None
        cfg = KiroCrewConfig()
        await apply(
            ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.browser_local_origins"}))
        )
        state.push_refresh.assert_called_once_with("config")
        await apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"browser.live.max_fps"})))
        assert state.push_refresh.call_count == 2
        await apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.model"})))
        assert state.push_refresh.call_count == 2, "an unrelated key pushes nothing"

    @pytest.mark.asyncio
    async def test_new_local_preview_hostnames_restart_kiros_chromium(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Kiro's Chromium maps listed hostnames to loopback by launch flag, so only a new
        browser sees a changed set: the applier stops the running one when the listed
        names differ, and leaves it alone when only a port or a loopback entry changed,
        or when it is the person's Chrome."""
        from kiro_crew.browser_harness import supervisor as harness_supervisor

        sup = SimpleNamespace(
            runs_kiro_chromium=True, kiro_chromium_starting=False, stop_soon=MagicMock()
        )
        monkeypatch.setattr(harness_supervisor, "get_supervisor", lambda _home: sup)
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        apply = self._register(state)["browser.settings"].callback()
        assert apply is not None
        old = KiroCrewConfig()
        new = KiroCrewConfig()
        new.dashboard.browser_local_origins = ["new.example:3000", "localhost:5173"]
        changed = frozenset({"dashboard.browser_local_origins"})

        await apply(ConfigChange(old=old, new=new, changed=changed))
        assert sup.stop_soon.call_count == 1

        ported = KiroCrewConfig()
        ported.dashboard.browser_local_origins = ["new.example:4000", "127.0.0.1:8080"]
        await apply(ConfigChange(old=new, new=ported, changed=changed))
        assert sup.stop_soon.call_count == 1, "same names: no restart"

        sup.runs_kiro_chromium = False  # a start a helper call runs itself, mid-start
        sup.kiro_chromium_starting = True
        await apply(ConfigChange(old=old, new=new, changed=changed))
        assert sup.stop_soon.call_count == 2, "a start under way is restarted too"

        sup.kiro_chromium_starting = False  # the person's own browser carries no mapping
        await apply(ConfigChange(old=old, new=new, changed=changed))
        assert sup.stop_soon.call_count == 2, "no Kiro Chromium: nothing to restart"

    @pytest.mark.asyncio
    async def test_a_new_browser_choice_releases_the_held_browser(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The supervisor reads `browser.choice` only when it starts a browser, so a
        held one is stopped when the choice changes and the next op starts the one
        the person picked. Nothing held, or the same choice, stops nothing."""
        from kiro_crew.browser_harness import supervisor as harness_supervisor

        sup = SimpleNamespace(
            holds_browser=True,
            runs_kiro_chromium=False,
            kiro_chromium_starting=False,
            stop_soon=MagicMock(),
        )
        monkeypatch.setattr(harness_supervisor, "get_supervisor", lambda _home: sup)
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        apply = self._register(state)["browser.settings"].callback()
        assert apply is not None
        old = KiroCrewConfig()
        old.browser.choice = "user_chrome"
        new = KiroCrewConfig()
        new.browser.choice = "kiro_chromium"
        changed = frozenset({"browser.choice"})

        await apply(ConfigChange(old=old, new=new, changed=changed))
        assert sup.stop_soon.call_count == 1

        await apply(ConfigChange(old=new, new=new, changed=changed))
        assert sup.stop_soon.call_count == 1, "same choice: no restart"

        sup.holds_browser = False
        await apply(ConfigChange(old=old, new=new, changed=changed))
        assert sup.stop_soon.call_count == 1, "nothing held: nothing to stop"

    @pytest.mark.asyncio
    async def test_an_auto_update_switch_written_outside_the_dashboard_pushes_a_refresh(
        self, cfg_file: Path
    ) -> None:
        """`kirocrew config set auto_update false`, or the same edit made in $EDITOR,
        reaches an open Settings -> About. Its switch reads `auto_update` through the
        dashboard's config query, which only a `config` refresh frame invalidates, and
        such a write reaches the gateway only through this watcher."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            # The watcher's tear reporter clears the config-syntax bell after a clean parse.
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        subs = self._register(state)
        w = live.watch()
        w.prime(KiroCrewConfig.load())
        assert KiroCrewConfig.load().overnight_update is False
        _write(
            cfg_file,
            {"agent": {"model": "model-a", "log_level": "INFO"}, "overnight_update": True},
        )
        change = await w.refresh_now()
        assert change is not None and change.changed == frozenset({"overnight_update"})
        assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
        sub = subs["overnight_update"]
        assert sub.prefixes == ("overnight_update",)
        cfg = KiroCrewConfig()
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.folder_sort"})))
        assert state.push_refresh.call_count == 1, "an unrelated key pushes nothing"

    @pytest.mark.asyncio
    async def test_the_update_reminders_switch_written_outside_the_dashboard_pushes_a_refresh(
        self, cfg_file: Path
    ) -> None:
        """`kirocrew config set dashboard.update_reminders false`, the same edit made in
        $EDITOR, or the switch flipped in another dashboard reaches every open one. The
        update popup, the top-bar pill and Settings -> About read the key through the
        dashboard's config query, which only a `config` refresh frame invalidates."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            # The watcher's tear reporter clears the config-syntax bell after a clean parse.
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        subs = self._register(state)
        w = live.watch()
        w.prime(KiroCrewConfig.load())
        assert KiroCrewConfig.load().dashboard.update_reminders is True
        _write(
            cfg_file,
            {
                "agent": {"model": "model-a", "log_level": "INFO"},
                "dashboard": {"update_reminders": False},
            },
        )
        change = await w.refresh_now()
        assert change is not None
        assert change.changed == frozenset({"dashboard.update_reminders"})
        assert change.new.dashboard.update_reminders is False
        assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
        sub = subs["dashboard.update_reminders"]
        assert sub.prefixes == ("dashboard.update_reminders",)
        cfg = KiroCrewConfig()
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"overnight_update"})))
        assert state.push_refresh.call_count == 1, "an unrelated key pushes nothing"

    @pytest.mark.asyncio
    async def test_the_smart_notification_switch_written_outside_the_dashboard_pushes_a_refresh(
        self, cfg_file: Path
    ) -> None:
        """`kirocrew config set dashboard.smart_notification true` or the switch flipped in
        another dashboard redraws every open bell: it reads the key through the config
        query, which only a `config` refresh frame invalidates."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        subs = self._register(state)
        w = live.watch()
        w.prime(KiroCrewConfig.load())
        assert KiroCrewConfig.load().dashboard.smart_notification is False
        _write(
            cfg_file,
            {
                "agent": {"model": "model-a", "log_level": "INFO"},
                "dashboard": {"smart_notification": True},
            },
        )
        change = await w.refresh_now()
        assert change is not None
        assert change.changed == frozenset({"dashboard.smart_notification"})
        assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
        sub = subs["dashboard.smart_notification"]
        cfg = KiroCrewConfig()
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"overnight_update"})))
        assert state.push_refresh.call_count == 1, "an unrelated key pushes nothing"
        # Session summaries feed the bell's briefs, so a change of theirs reaches it too.
        assert sub.prefixes == (
            "dashboard.smart_notification",
            "dashboard.smart_notification_remote_crews",
            "session_summary.enabled",
        )
        changed = frozenset({"session_summary.enabled"})
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=changed))
        assert state.push_refresh.call_count == 2

    @pytest.mark.asyncio
    async def test_a_workspace_made_outside_this_dashboard_pushes_a_refresh(
        self, cfg_file: Path
    ) -> None:
        """A workspace created in another dashboard or window, or with `kirocrew
        workspace create`, is offered in every open Bot's Workspace list. Those lists
        read a query that never goes stale on its own, so without this frame an open
        dashboard kept offering the workspaces it first read."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            # The watcher's tear reporter clears the config-syntax bell after a clean parse.
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        subs = self._register(state)
        w = live.watch()
        w.prime(KiroCrewConfig.load())
        assert "myproj" not in KiroCrewConfig.load().workspaces
        _write(
            cfg_file,
            {
                "agent": {"model": "model-a", "log_level": "INFO"},
                "workspaces": {"default": {"dir": "workspace"}, "myproj": {"dir": "myproj"}},
            },
        )
        change = await w.refresh_now()
        assert change is not None and "myproj" in change.new.workspaces
        assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
        assert subs["workspaces"].prefixes == ("workspaces", "default_workspace")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("folder_sort", "name"),
            ("session_sort", "name-asc"),
            ("show_unread_dot", False),
            ("recent_tint_count", 3),
            ("expand_linked_items", True),
            ("unfiled_sessions_above_folders", True),
        ],
    )
    async def test_a_sidebar_view_setting_written_outside_the_dashboard_pushes_a_refresh(
        self, cfg_file: Path, key: str, value: object
    ) -> None:
        """`kirocrew config set dashboard.folder_sort name`, the same edit made in $EDITOR,
        or an approved change card reaches every open sidebar. The sidebar and its folder
        pickers read these keys through the dashboard's config query, which only a `config`
        refresh frame invalidates, and such a write reaches the gateway only through this
        watcher."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            # The watcher's tear reporter clears the config-syntax bell after a clean parse.
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        subs = self._register(state)
        w = live.watch()
        w.prime(KiroCrewConfig.load())
        assert getattr(KiroCrewConfig.load().dashboard, key) != value
        _write(
            cfg_file,
            {"agent": {"model": "model-a", "log_level": "INFO"}, "dashboard": {key: value}},
        )
        change = await w.refresh_now()
        assert change is not None and change.changed == frozenset({f"dashboard.{key}"})
        assert getattr(change.new.dashboard, key) == value
        assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
        sub = subs["dashboard.sidebar_view"]
        assert f"dashboard.{key}" in sub.prefixes
        cfg = KiroCrewConfig()
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"overnight_update"})))
        assert state.push_refresh.call_count == 1, "an unrelated key pushes nothing"

    def test_the_chat_default_model_has_an_applier(self) -> None:
        """``agent.model`` has an applier, like ``agent.role_models.background``.

        Both are baked into ``~/.kiro/agents/kirocrew.json``, which kiro-cli reads at
        ``--agent`` startup, so both need the spec rebuild to reach new sessions.
        """
        subs = self._register(SimpleNamespace(workflow_service=None, channel_manager=None))
        assert "agent.model" in subs

    @pytest.mark.asyncio
    async def test_the_chat_default_model_applier_rebuilds_only_when_touched(self) -> None:
        """It fires on its own leaf and stays out of every other change.

        The rebuild is not free -- it rewrites the spec files -- so an unrelated
        config write must not pay for one, the same discrimination
        ``_apply_background_model`` makes with its ``change.touched`` guard.
        """
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            _agent_folder_signatures={},
        )
        apply = self._register(state)["agent.model"].callback()
        rebuilds: list[int] = []
        cfg = KiroCrewConfig()

        def _rebuild() -> tuple[Path, bool]:
            rebuilds.append(1)
            return (Path("/tmp/kirocrew.json"), True)

        with patch("kiro_crew.agent.rebuild_agent_config_reporting", _rebuild):
            await apply(
                ConfigChange(old=KiroCrewConfig(), new=cfg, changed=frozenset({"agent.model"}))
            )
            assert rebuilds == [1], "a touched agent.model rebuilds the spec"
            state.push_refresh.assert_called_once_with("agents")
            await apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.log_level"})))
            assert rebuilds == [1], "an untouched agent.model rebuilds nothing"
            state.push_refresh.assert_called_once_with("agents")

    @pytest.mark.asyncio
    async def test_a_successful_rebuild_reconciles_the_warm_pool(self) -> None:
        """The rebuild must re-drain the warm pool to close the ordering race.

        SessionManager runs ``refresh_defaults`` before this applier, against the old
        spec, so the applier refreshes again after the rebuild. Passing ``change.new``
        keeps the refresh off disk on the loop.
        """
        sessions = SimpleNamespace(refresh_defaults=AsyncMock())
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            _agent_folder_signatures={},
            sessions=sessions,
        )
        apply = self._register(state)["agent.model"].callback()
        new_cfg = KiroCrewConfig()
        change = ConfigChange(old=KiroCrewConfig(), new=new_cfg, changed=frozenset({"agent.model"}))
        with patch(
            "kiro_crew.agent.rebuild_agent_config_reporting",
            lambda: (Path("/tmp/kirocrew.json"), True),
        ):
            await apply(change)
        sessions.refresh_defaults.assert_awaited_once_with(cfg=new_cfg)
        state.push_refresh.assert_called_once_with("agents")

    @pytest.mark.asyncio
    async def test_a_failed_rebuild_notifies_and_defers_for_retry(self) -> None:
        """A durable config write must not silently claim the stale spec is live.

        The dashboard receives an actionable error, no refresh advertises the
        unapplied value, and the exception reaches ConfigWatch so it records the
        applier as stale and retries it on later ticks.
        """
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            notify=MagicMock(),
        )
        apply = self._register(state)["agent.model"].callback()

        def _boom() -> tuple[Path, bool]:
            raise OSError("spec directory is read-only")

        with (
            patch("kiro_crew.agent.rebuild_agent_config_reporting", _boom),
            pytest.raises(OSError, match="spec directory is read-only"),
        ):
            await apply(
                ConfigChange(
                    old=KiroCrewConfig(),
                    new=KiroCrewConfig(),
                    changed=frozenset({"agent.model"}),
                )
            )
        state.push_refresh.assert_not_called()
        state.notify.assert_called_once()
        assert state.notify.call_args.args[:2] == (
            "agent",
            "Default model could not be applied",
        )
        assert state.notify.call_args.args[2] == (
            "The setting was saved but new sessions will keep using the previous model. "
            "Kiro Crew retries automatically; check the gateway logs if this persists."
        )

    @pytest.mark.asyncio
    async def test_a_refused_rebuild_is_not_reported_as_applied(self) -> None:
        """A shared-home refusal returns ``wrote=False`` WITHOUT writing the spec.

        ``rebuild_agent_config_reporting`` returns the path even when the guard declines.
        The applier treats that like an error: notify once, no refresh, and re-raise so
        ConfigWatch retries.
        """
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            notify=MagicMock(),
        )
        apply = self._register(state)["agent.model"].callback()

        def _refused() -> tuple[Path, bool]:
            return (Path("/home/x/.kiro/agents/kirocrew.json"), False)

        with (
            patch("kiro_crew.agent.rebuild_agent_config_reporting", _refused),
            pytest.raises(RuntimeError, match="refused"),
        ):
            await apply(
                ConfigChange(
                    old=KiroCrewConfig(),
                    new=KiroCrewConfig(),
                    changed=frozenset({"agent.model"}),
                )
            )
        state.push_refresh.assert_not_called()
        state.notify.assert_called_once()
        assert state.notify.call_args.args[:2] == (
            "agent",
            "Default model could not be applied",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("outcome", ["raised", "unreadable"])
    async def test_a_background_model_rebuild_that_did_not_land_defers_for_retry(
        self, outcome: str
    ) -> None:
        """ConfigWatch retries only an applier that raises. A swallowed failure, or
        an unwritten rebuild logged as rebuilt, left the lite and heartbeat specs
        on the previous background model until a restart."""
        state = SimpleNamespace(workflow_service=None, channel_manager=None)
        apply = self._register(state)["agent.role_models.background"].callback()

        def _rebuild() -> tuple[Path, bool]:
            if outcome == "raised":
                raise OSError("spec directory is read-only")
            return (Path("/home/x/.kiro/agents/kirocrew.json"), False)

        with (
            # Mocked so the code on main, which calls this one, touches no real spec.
            patch("kiro_crew.agent.rebuild_agent_config", MagicMock()),
            patch("kiro_crew.agent.rebuild_agent_config_reporting", _rebuild),
            pytest.raises((OSError, RuntimeError)),
        ):
            await apply(
                ConfigChange(
                    old=KiroCrewConfig(),
                    new=KiroCrewConfig(),
                    changed=frozenset({"agent.role_models.background"}),
                )
            )

    @pytest.mark.asyncio
    async def test_a_shared_home_refusal_is_audited_by_the_rebuild_and_retried(self) -> None:
        """A refusal goes through the rebuild, whose guard writes the denied audit
        row, and is deferred for retry like any unwritten rebuild: the same
        contract the agent.model applier runs under."""
        state = SimpleNamespace(workflow_service=None, channel_manager=None)
        apply = self._register(state)["agent.role_models.background"].callback()
        spec = Path("/home/x/.kiro/agents/kirocrew.json")
        change = ConfigChange(
            old=KiroCrewConfig(),
            new=KiroCrewConfig(),
            changed=frozenset({"agent.role_models.background"}),
        )
        rebuild = MagicMock(return_value=(spec, False))
        with (
            patch("kiro_crew.agent.rebuild_agent_config_reporting", rebuild),
            pytest.raises(RuntimeError, match="shared agent home"),
        ):
            await apply(change)
        rebuild.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("key", ["agent.model", "agent.role_models.background"])
    async def test_a_lasting_refusal_is_rebuilt_once_per_saved_value(self, key: str) -> None:
        """Every refused rebuild writes a denied audit row and a refusal can last the
        whole process, so rebuilding on every retry wrote one row per watcher tick. A
        retry of a refused value asks the guard read-only and rebuilds only once it stops
        declining; a newly saved value is rebuilt, and so audited, straight away."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            notify=MagicMock(),
            _agent_folder_signatures={},
        )
        apply = self._register(state)[key].callback()

        def saved(value: str) -> ConfigChange:
            cfg = KiroCrewConfig()
            if key == "agent.model":
                cfg.agent.model = value
            else:
                cfg.agent.role_models = {"background": value}
            return ConfigChange(old=KiroCrewConfig(), new=cfg, changed=frozenset({key}))

        spec = Path("/home/x/.kiro/agents/kirocrew.json")
        rebuild = MagicMock(return_value=(spec, False))
        declined = MagicMock(return_value=spec)
        with (
            patch("kiro_crew.agent.rebuild_agent_config_reporting", rebuild),
            patch("kiro_crew.agent._decline_shared_agent_home", declined),
        ):
            for _tick in range(3):
                with pytest.raises(RuntimeError, match="shared agent home"):
                    await apply(saved("model-a"))
            assert rebuild.call_count == 1, "a retry of a refused value skips the rebuild"
            assert declined.call_args_list == [call(audit=False)] * 2

            with pytest.raises(RuntimeError, match="shared agent home"):
                await apply(saved("model-b"))
            assert rebuild.call_count == 2, "a newly saved value is rebuilt at once"

            rebuild.side_effect = OSError("spec directory is read-only")
            with pytest.raises(OSError):
                await apply(saved("model-c"))
            rebuild.side_effect = None
            with pytest.raises(RuntimeError, match="shared agent home"):
                await apply(saved("model-b"))
            assert rebuild.call_count == 4, "saving a value again after a raise rebuilds it"

            declined.return_value = None
            rebuild.return_value = (spec, True)
            await apply(saved("model-b"))
            assert rebuild.call_count == 5, "a refusal that clears is rebuilt on the next retry"

    @pytest.mark.asyncio
    async def test_successful_retry_notifies_that_the_saved_model_is_active(self) -> None:
        """Recovery must resolve the operator-visible failure state."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            _agent_folder_signatures={},
            notify=MagicMock(),
        )
        apply = self._register(state)["agent.model"].callback()
        attempts = 0

        def _rebuild() -> tuple[Path, bool]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("spec directory is read-only")
            return (Path("/tmp/kirocrew.json"), True)

        change = ConfigChange(
            old=KiroCrewConfig(),
            new=KiroCrewConfig(),
            changed=frozenset({"agent.model"}),
        )
        with patch("kiro_crew.agent.rebuild_agent_config_reporting", _rebuild):
            with pytest.raises(OSError, match="spec directory is read-only"):
                await apply(change)
            await apply(change)

        state.push_refresh.assert_called_once_with("agents")
        assert [call.args[:2] for call in state.notify.call_args_list] == [
            ("agent", "Default model could not be applied"),
            ("agent", "Default model applied"),
        ]
        assert state.notify.call_args_list[-1].args[2] == (
            "The saved default model is now active. New sessions will use it."
        )
        # The dashboard copy each note names (notifMeta.tsx SYSTEM_NOTE_TITLE_KEY).
        assert [call.kwargs["i18n"] for call in state.notify.call_args_list] == [
            {"id": "default_model_failed"},
            {"id": "default_model_applied"},
        ]

    @pytest.mark.asyncio
    async def test_the_channel_manager_binds_its_caps_in_its_constructor(
        self, tmp_path: Path
    ) -> None:
        from kiro_crew.channel import ChannelManager

        live.reset_for_tests()
        mgr = ChannelManager(
            broadcast_fn=lambda *_a, **_k: None,
            max_channels=2,
            max_agents=3,
            channels_dir=str(tmp_path),
        )
        names = {s.name for s in live.watch().subscriptions()}
        assert {"bind[agent.max_channels]", "bind[agent.max_channel_agents]"} <= names
        await live.watch()._dispatch(
            ConfigChange(
                old=None,
                new=self._cfg(max_channels=7, max_channel_agents=9),
                changed=frozenset({"agent.max_channels"}),
            )
        )
        assert (mgr._max_channels, mgr._max_agents) == (7, 3), "only the touched leaf moves"
        await live.watch()._dispatch(
            ConfigChange(
                old=None,
                new=self._cfg(max_channels=7, max_channel_agents=9),
                changed=frozenset({"agent.max_channel_agents"}),
            )
        )
        assert (mgr._max_channels, mgr._max_agents) == (7, 9)

    @pytest.mark.asyncio
    async def test_the_workflow_service_binds_its_ceiling_in_its_constructor(self) -> None:
        from kiro_crew.workflows.service import WorkflowService

        live.reset_for_tests()
        svc = WorkflowService(sessions=SimpleNamespace(), timeout_secs=600)
        assert "bind[agent.workflow_run_timeout_secs]" in {
            s.name for s in live.watch().subscriptions()
        }
        await live.watch()._dispatch(
            ConfigChange(
                old=None,
                new=self._cfg(workflow_run_timeout_secs=1800),
                changed=frozenset({"agent.workflow_run_timeout_secs"}),
            )
        )
        assert svc.timeout_secs == 1800
        await live.watch()._dispatch(
            ConfigChange(
                old=None,
                new=self._cfg(workflow_run_timeout_secs=900),
                changed=frozenset({"agent.max_channels"}),
            )
        )
        assert svc.timeout_secs == 1800, "an untouched leaf leaves the ceiling alone"

    def test_log_level_applier_is_registered_on_its_own_path(self) -> None:
        from kiro_crew.dashboard.handlers.updates import apply_log_level_from_config

        subs = self._register(SimpleNamespace(workflow_service=None, channel_manager=None))
        sub = subs["agent.log_level"]
        assert sub.prefixes == ("agent.log_level",)
        assert sub.callback() is apply_log_level_from_config

    def test_a_feature_preview_change_tells_every_dashboard_to_refresh(self) -> None:
        """A switch saved from one dashboard reaches the other open ones.

        They read the switches from a config query that never goes stale on its
        own, so only a refresh frame makes them re-read it. An unrelated write
        pushes nothing.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["dashboard.feature_previews"]
        assert sub.prefixes == ("dashboard.feature_previews",)
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.log_level"})))
        state.push_refresh.assert_not_called()
        apply(
            ConfigChange(
                old=cfg, new=cfg, changed=frozenset({"dashboard.feature_previews.explore"})
            )
        )
        state.push_refresh.assert_called_once_with("config")

    @pytest.mark.asyncio
    async def test_an_instance_label_written_outside_the_dashboard_pushes_a_refresh(
        self, cfg_file: Path
    ) -> None:
        """`kirocrew config set dashboard.instance_label Mac`, or the same edit made
        in $EDITOR, reaches every open dashboard. The tab title, the crew switcher's
        Local chip and the sidebar's Local group read the label off the branding
        query, which never goes stale on its own, so only a refresh frame updates
        them. The label adopted is the sanitized one, and an unrelated key pushes
        nothing."""
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        subs = self._register(state)
        w = live.watch()
        w.prime(KiroCrewConfig.load())
        assert KiroCrewConfig.load().dashboard.instance_label == ""
        _write(
            cfg_file,
            {
                "agent": {"model": "model-a", "log_level": "INFO"},
                "dashboard": {"instance_label": "Mac {x}"},
            },
        )
        change = await w.refresh_now()
        assert change is not None
        assert change.changed == frozenset({"dashboard.instance_label"})
        assert change.new.dashboard.instance_label == "Mac x"
        assert [c.args for c in state.push_refresh.call_args_list] == [("instance_label",)]
        sub = subs["dashboard.instance_label"]
        assert sub.prefixes == ("dashboard.instance_label",)
        cfg = KiroCrewConfig()
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.folder_sort"})))
        assert state.push_refresh.call_count == 1, "an unrelated key pushes nothing"

    def test_a_command_bar_switch_change_tells_every_dashboard_to_refresh(self) -> None:
        """`kirocrew config set dashboard.command_bar_enabled` reaches open dashboards.

        The shell picks what the shortcut opens from a config query that never goes
        stale on its own, so only a refresh frame makes it re-read the switch. An
        unrelated dashboard write pushes nothing.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["dashboard.command_bar_enabled"]
        assert sub.prefixes == ("dashboard.command_bar_enabled",)
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.folder_sort"})))
        state.push_refresh.assert_not_called()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.command_bar_enabled"})))
        state.push_refresh.assert_called_once_with("config")

    @pytest.mark.parametrize(
        "key", ["decisions.bucket", "decisions.nudge_wake.provider", "decisions.provider.endpoint"]
    )
    def test_a_decisions_setting_change_tells_every_dashboard_to_refresh(self, key: str) -> None:
        """A share, a judge or an address set outside the card reaches its lines.

        They are written from reads that never go stale on their own. An unrelated write
        pushes nothing.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["decisions.card"]
        assert sub.prefixes == ("decisions",)
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.model"})))
        state.push_refresh.assert_not_called()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({key})))
        state.push_refresh.assert_called_once_with("decisions")

    @pytest.mark.parametrize("name", ["endpoint", "model", "api_key"])
    def test_a_provider_change_from_outside_the_card_asks_the_decision_model_again(
        self, name: str
    ) -> None:
        """What it last failed with may be put right by the new value."""
        from kiro_crew.decisions import pause
        from kiro_crew.decisions.impl_systemone import ProviderHttpError

        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        apply = self._register(state)["decisions.card"].callback()
        cfg = KiroCrewConfig()
        pause.Attempt("m", pause.generation()).failed(ProviderHttpError(401))
        others = {"decisions.bucket", "decisions.provider.timeout_ms"}
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset(others)))
        assert pause.held("m")
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({f"decisions.provider.{name}"})))
        assert not pause.held("m")

    @pytest.mark.parametrize("key", ["agent.sandbox", "agent.sandbox_allow_unsandboxed_exec"])
    def test_a_sandbox_setting_change_tells_every_dashboard_to_refresh(self, key: str) -> None:
        """A saved sandbox setting reaches the Security page's Process Sandbox row.

        The row reads the posture answer from a query no config save invalidates, so
        only a refresh frame makes an open dashboard re-read it. An unrelated agent
        write pushes nothing.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["agent.sandbox.posture"]
        assert sub.prefixes == ("agent.sandbox", "agent.sandbox_allow_unsandboxed_exec")
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.model"})))
        state.push_refresh.assert_not_called()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({key})))
        state.push_refresh.assert_called_once_with("config")

    @pytest.mark.parametrize(
        "key",
        ["dashboard.channels_enabled", "dashboard.schedule_enabled", "dashboard.bots_enabled"],
    )
    def test_a_sidebar_switch_change_tells_every_dashboard_to_refresh(self, key: str) -> None:
        """`kirocrew app enable channels` or a `config set` of a sidebar switch reaches
        open dashboards.

        The Channels, Schedule and Bots sidebar rows read a config query that never goes
        stale on its own, so only a refresh frame makes them re-read the switch. An
        unrelated dashboard write pushes nothing.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["dashboard.sidebar_switches"]
        assert sub.prefixes == (
            "dashboard.channels_enabled",
            "dashboard.schedule_enabled",
            "dashboard.bots_enabled",
        )
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.folder_sort"})))
        state.push_refresh.assert_not_called()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({key})))
        state.push_refresh.assert_called_once_with("config")

    def test_a_language_change_tells_every_dashboard_to_refresh(self) -> None:
        """A new ``dashboard.language`` reaches the title-prompt preview in every tab.

        The gateway words the preview in that language and the preview's query never
        goes stale on its own, so only a refresh frame, pushed once the value is in
        force, makes an open dashboard re-read it, the one that saved it included.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["dashboard.language"]
        assert sub.prefixes == ("dashboard.language",)
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.folder_sort"})))
        state.push_refresh.assert_not_called()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.language"})))
        state.push_refresh.assert_called_once_with("config")

    def test_an_app_mute_change_tells_every_dashboard_to_refresh(self) -> None:
        """An app muted from one dashboard is muted in the other open ones too.

        Each reads ``apps.<name>.mute_sessions`` off its cached config to silence
        that app's sessions, and only a refresh frame makes it re-read that cache.
        """
        state = SimpleNamespace(
            workflow_service=None, channel_manager=None, push_refresh=MagicMock()
        )
        sub = self._register(state)["apps"]
        assert sub.prefixes == ("apps",)
        apply = sub.callback()
        cfg = KiroCrewConfig()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.log_level"})))
        state.push_refresh.assert_not_called()
        apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"apps.notes.mute_sessions"})))
        state.push_refresh.assert_called_once_with("config")

    @pytest.mark.asyncio
    async def test_switching_the_terminal_off_ends_every_registered_shell(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``dashboard.terminal.enabled`` going false ends each registered shell at once,
        rather than leaving it to the orphan sweep, and closes its tab with the
        shell-exited code; a redial is refused at once despite the 30 s gate cache.
        Switching it back on ends nothing."""
        from kiro_crew.dashboard.handlers import terminal

        ws = AsyncMock()
        ws.closed = False
        first = terminal._TerminalSession(
            session_id="s1", master_fd=-1, ws=ws  # wokeignore:rule=master
        )
        second = terminal._TerminalSession(session_id="s2", master_fd=-1)  # wokeignore:rule=master
        registry: dict[str, Any] = {"s1": first, "s2": second, "s3": None}
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            _terminal_sessions=registry,
            _background_tasks=set(),
        )
        apply = self._register(state)["dashboard.terminal.enabled"].callback()
        kill = AsyncMock()
        monkeypatch.setattr(terminal, "_kill_session", kill)
        monkeypatch.setattr(terminal, "_enabled_cache", [True, float("inf")])
        monkeypatch.setattr(terminal, "_get_config", lambda request: {"enabled": False})
        on, off = KiroCrewConfig(), KiroCrewConfig()
        off.dashboard.terminal = {"enabled": False}

        async def dispatch(old: KiroCrewConfig, new: KiroCrewConfig) -> None:
            changed = frozenset({"dashboard.terminal.enabled"})
            await apply(ConfigChange(old=old, new=new, changed=changed))
            await asyncio.gather(*state._background_tasks)

        await dispatch(off, on)
        kill.assert_not_awaited()
        await dispatch(on, off)

        assert kill.await_args_list == [call(first), call(second)]
        assert registry == {"s3": None}, "a reservation has no shell to end"
        ws.close.assert_awaited_once_with(code=4001)
        assert terminal._is_enabled(object()) is False

    @pytest.mark.asyncio
    async def test_the_provider_switch_runs_off_the_watcher_cycle_exactly_once(self) -> None:
        """``reload_provider_factory`` clears the session registry and then shuts
        the retired providers down one at a time, which can outlast the applier
        bound. Awaited inside the applier, a timeout would cancel it mid-shutdown
        and the retry would clear the sessions created with the new provider in
        between. So the applier schedules the switch as a tracked task and
        returns at once; the switch itself runs once, with the changed config."""
        release = asyncio.Event()
        entered = asyncio.Event()
        calls: list[Any] = []

        async def reload_provider_factory(*, cfg: Any) -> None:
            calls.append(cfg)
            entered.set()
            # The test releases this once its bounded asserts pass; the bound only
            # names a lost run if that release never comes.
            await await_until(release, timeout=30, what="the stubbed provider reload")

        slot = SimpleNamespace(model="claude-x", _model_pick_gen=0)
        pushed: list[bool] = []
        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            sessions=SimpleNamespace(reload_provider_factory=reload_provider_factory),
            _slots={"s1": slot},
            push_slots_update=lambda: pushed.append(True),
            _background_tasks=set(),
        )
        apply = self._register(state)["agent.provider"].callback()
        cfg = KiroCrewConfig()
        with patch("kiro_crew.agent.rebuild_agent_config", lambda: None):
            await await_until(
                asyncio.ensure_future(
                    apply(
                        ConfigChange(
                            old=KiroCrewConfig(), new=cfg, changed=frozenset({"agent.provider"})
                        )
                    )
                )
            )
            assert len(state._background_tasks) == 1, "the switch is a tracked task"
            await await_until(entered)
            assert calls == [cfg], "the switch runs once, with the changed config"
            assert slot.model == "claude-x", "slot models clear only after the reload"
            release.set()
            await asyncio.gather(*state._background_tasks)
        assert calls == [cfg]
        assert slot.model == "" and slot._model_pick_gen == 1 and pushed == [True]
        # Stamped as the runtime's own write, so a reader that treats a moved
        # generation as a person's pick (a crew's triage switch) skips it.
        assert slot._model_runtime_pick_gen == 1
        assert state._background_tasks == set(), "the task drops out of the registry when done"
        # An unrelated leaf schedules nothing.
        await apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agent.log_level"})))
        assert state._background_tasks == set()

    @pytest.mark.asyncio
    async def test_the_provider_switch_installs_the_snapshot_current_at_install_time(
        self,
    ) -> None:
        """The task runs off the cycle, so by the time it installs, a later change
        may already be in force; installing the document it was scheduled with
        would revert that. It installs the watcher's current snapshot instead --
        unless that snapshot is torn, which holds defaults."""
        from dataclasses import replace

        calls: list[Any] = []

        async def reload_provider_factory(*, cfg: Any) -> None:
            calls.append(cfg)

        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            sessions=SimpleNamespace(reload_provider_factory=reload_provider_factory),
            _slots={},
            push_slots_update=lambda: None,
            _background_tasks=set(),
        )
        apply = self._register(state)["agent.provider"].callback()
        scheduled = KiroCrewConfig()
        newer = replace(KiroCrewConfig(), agent=replace(KiroCrewConfig().agent, model="newer"))
        torn = replace(KiroCrewConfig(), _degraded_sections=frozenset({"agent"}))
        change = ConfigChange(
            old=KiroCrewConfig(), new=scheduled, changed=frozenset({"agent.provider"})
        )
        with patch("kiro_crew.agent.rebuild_agent_config", lambda: None):
            with patch("kiro_crew.config.live.snapshot", return_value=newer):
                await apply(change)
                await asyncio.gather(*state._background_tasks)
            with patch("kiro_crew.config.live.snapshot", return_value=torn):
                await apply(change)
                await asyncio.gather(*state._background_tasks)
        assert calls == [newer, scheduled]

    def test_every_applier_is_registered_and_scoped(self) -> None:
        import ast
        import inspect

        from kiro_crew.dashboard.server_runtime import config_watch

        subs = self._register(SimpleNamespace(workflow_service=None, channel_manager=None))
        assert subs, "no config-watch subscription was registered"
        # Every applier closure ``_register_config_watch`` defines is some
        # subscription's callback, so an applier written but left out of the
        # subscription list fails here.
        (register,) = [
            node
            for node in ast.walk(ast.parse(inspect.getsource(config_watch)))
            if isinstance(node, ast.FunctionDef) and node.name == "_register_config_watch"
        ]
        appliers = {
            node.name
            for node in register.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith(("_apply_", "_push_", "_sync_", "_count_", "_alarm_"))
        }
        assert appliers, "no applier closure was found in _register_config_watch"
        registered = {getattr(sub.callback(), "__name__", "") for sub in subs.values()}
        assert sorted(appliers - registered) == []
        # None of them is a catch-all: an unrelated write must dispatch nothing.
        for sub in subs.values():
            assert sub.prefixes, f"{sub.name} would fire on every reload"

    def test_the_watcher_is_not_an_on_startup_hook_but_is_stopped_on_cleanup(self) -> None:
        """``no-new-work-on-gateway-boot-path``: ``on_startup`` runs before the socket
        binds, so the watcher is started post-bind by ``_kick_config_watch``; only the
        cleanup hook is registered at build time."""
        from aiohttp import web

        from kiro_crew.dashboard.server import _register_config_watch

        app = web.Application()
        _register_config_watch(
            app, SimpleNamespace(workflow_service=None, set_dynamic_cards_enabled=MagicMock()), None
        )
        assert not any("config_watch" in cb.__name__ for cb in app.on_startup)
        assert any(cb.__name__ == "_config_watch_shutdown" for cb in app.on_cleanup)

    @pytest.mark.asyncio
    async def test_the_post_bind_kick_starts_the_watcher_as_a_tracked_task(
        self, cfg_file: Path
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard.server import _kick_config_watch, _register_config_watch

        app = web.Application()
        initial = KiroCrewConfig.load()
        state = SimpleNamespace(
            workflow_service=None, _background_tasks=set(), set_dynamic_cards_enabled=MagicMock()
        )
        _register_config_watch(app, state, initial)
        _kick_config_watch(app, state)
        assert len(state._background_tasks) == 1
        await asyncio.gather(*state._background_tasks)
        try:
            assert live.watch().started
            assert live.snapshot() is not None
        finally:
            await live.watch().stop()

    @pytest.mark.asyncio
    async def test_the_kick_primes_the_snapshot_before_yielding(self, cfg_file: Path) -> None:
        """A transport started right after the kick, before the background task has
        run, must already see the boot config: the per-turn readers fall back to a
        disk load on a ``None`` snapshot, and that fallback must be unreachable in a
        running gateway."""
        from aiohttp import web

        from kiro_crew.dashboard.server import _kick_config_watch, _register_config_watch

        app = web.Application()
        initial = KiroCrewConfig.load()
        state = SimpleNamespace(
            workflow_service=None, _background_tasks=set(), set_dynamic_cards_enabled=MagicMock()
        )
        _register_config_watch(app, state, initial)
        _kick_config_watch(app, state)
        try:
            # No await between the kick and this read: the task has not run yet.
            assert not live.watch().started
            assert live.snapshot() is initial
            await asyncio.gather(*state._background_tasks)
            # The deferred start re-primes the same config; the first cycle's
            # reload-and-diff is unchanged.
            assert live.watch().started
            assert live.snapshot() is initial
        finally:
            await live.watch().stop()

    @pytest.mark.asyncio
    async def test_a_file_write_reaches_the_workflow_ceiling(self, cfg_file: Path) -> None:
        """End to end: config.json -> ConfigWatch -> the WorkflowService's own bind."""
        from kiro_crew.workflows.service import WorkflowService

        svc = WorkflowService(sessions=SimpleNamespace(), timeout_secs=600)
        w = live.watch()  # the constructor bound on the singleton
        w.prime(KiroCrewConfig.load())
        assert "bind[agent.workflow_run_timeout_secs]" in {s.name for s in w.subscriptions()}
        _write(cfg_file, {"agent": {"model": "model-a", "workflow_run_timeout_secs": 2400}})
        change = await w.refresh_now()
        assert change is not None and change.touched("agent.workflow_run_timeout_secs")
        assert svc.timeout_secs == 2400
