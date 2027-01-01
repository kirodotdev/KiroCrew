"""Config hot-reload for the CHANNEL-BOOT area.

A channel's CONNECTION parameters apply by restarting that one channel; nothing else
in a reload touches a live socket. Pinned: each ``_hoist_<channel>`` sets every
attribute its boot factory reads (both sides derived by AST); ``restart_channel``
re-points ``dispatcher.transport`` at the new handle; only ``boot_keys`` paths
restart; Slack (host-managed socket) is reconciled in place, never restarted;
``enterprise.reload_allowed_team_ids`` fails closed on a degraded read;
``channel_restart_required`` answers from the SCHEMA, per field for WhatsApp.

Reloads use ``live.watch().prime(cfg)`` plus a direct applier call; no poll task.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from _hot_reload_helpers import cfg_with as _cfg_with
from _hot_reload_helpers import change as _change

from kiro_crew import part_restarters
from kiro_crew.channels import builtin_channel_descriptors
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.channel_folders import channel_restart_required
from kiro_crew.messaging import registry
from kiro_crew.slack import gateway as gw
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import await_until, finished

# Fixtures + helpers


def _make_orchestrator() -> GatewayOrchestrator:
    """A Slack-less orchestrator: the hoists and appliers need nothing more."""
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        return GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)


def _bootable_types() -> tuple[str, ...]:
    return tuple(d.channel_type for d in registry.bootable(builtin_channel_descriptors()))


# 1. Hoist-attribute parity


def _self_attrs_assigned(func) -> set[str]:
    """Every ``self.<name>`` assigned (or annotated-assigned) in *func*."""
    tree = ast.parse(_dedent(inspect.getsource(func)))
    names: set[str] = set()
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for t in targets:
            if (
                isinstance(t, ast.Attribute)
                and isinstance(t.value, ast.Name)
                and t.value.id == "self"
            ):
                names.add(t.attr)
    return names


def _dedent(src: str) -> str:
    lines = src.splitlines()
    pad = min((len(ln) - len(ln.lstrip()) for ln in lines if ln.strip()), default=0)
    return "\n".join(ln[pad:] for ln in lines)


def _orch_attrs_consumed(channel_type: str) -> set[str]:
    """``orch._<channel>_*`` names the channel's own boot factory reads.

    Derived from the factory's source rather than listed here, so an attribute
    the extraction dropped surfaces as a name nothing hoists. Both access
    shapes the factories use are collected: a plain ``orch._x`` attribute load
    and a ``getattr(orch, "_x", default)`` with a literal name.
    """
    prefix = f"_{channel_type}_"
    runtime = Path(gw.__file__).with_name("gateway_runtime")
    paths = [
        Path(gw.__file__).with_name("gateway.py").parent.parent / channel_type / "gateway.py",
        Path(gw.__file__),
        # The constructor and the channel boot (hoists, transports) are composed
        # into the facade from these owners.
        runtime / "orchestrator_init.py",
        runtime / "channel_boot.py",
    ]
    found: set[str] = set()
    for path in paths:
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr.startswith(prefix):
                found.add(node.attr)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
                and node.args[1].value.startswith(prefix)
            ):
                found.add(node.args[1].value)
    return found


#: Attributes a channel's boot factory reads that NO ``_hoist_*`` sets, and did
#: not set before the extraction either -- the factory supplies its own default,
#: so they are optional hooks rather than hoist outputs. Kept as a short, named
#: exemption list (never a copy of the attribute list) so a NEWLY unhoisted
#: attribute fails and has to be justified here on purpose.
_HOIST_EXEMPT: dict[str, frozenset[str]] = {
    # ``getattr(orch, "_weixin_home", "") or str(data_home())``.
    "weixin": frozenset({"_weixin_home"}),
    # ``getattr(orch, "_feishu_sdk_install_task", None)``: the one-per-start
    # SDK install handle. A hoist would reset it on ``restart_channel`` and
    # let a second install start.
    "feishu": frozenset({"_feishu_sdk_install_task"}),
}


class TestHoistAttributeParity:
    def test_every_bootable_channel_has_a_hoist(self):
        missing = [c for c in _bootable_types() if not hasattr(GatewayOrchestrator, f"_hoist_{c}")]
        assert missing == [], f"bootable channels without a _hoist_<channel>: {missing}"

    def test_hoist_sets_the_enabled_flag_the_factory_gates_on(self):
        for channel_type in _bootable_types():
            hoist = getattr(GatewayOrchestrator, f"_hoist_{channel_type}")
            assert f"_{channel_type}_enabled" in _self_attrs_assigned(hoist), channel_type

    def test_hoist_sets_every_channel_attribute_its_boot_factory_consumes(self):
        """The parity claim: every attribute a boot factory reads is hoisted.

        Both sides are DERIVED from source. The only list is ``_HOIST_EXEMPT``: an
        entry there says the factory owns that default.
        """
        gaps: dict[str, set[str]] = {}
        for channel_type in _bootable_types():
            hoist = getattr(GatewayOrchestrator, f"_hoist_{channel_type}")
            produced = _self_attrs_assigned(hoist)
            # The client mirror is lifecycle, not hoist: restart_channel clears it
            # through setattr and the factory writes the live handle back.
            exempt = _HOIST_EXEMPT.get(channel_type, frozenset()) | {f"_{channel_type}_client"}
            missing = _orch_attrs_consumed(channel_type) - produced - exempt
            if missing:
                gaps[channel_type] = missing
        assert gaps == {}, f"attributes consumed at boot but no longer hoisted: {gaps}"

    def test_the_exemption_list_names_nothing_a_hoist_already_sets(self):
        """A stale exemption would hide a later real deletion."""
        for channel_type, exempt in _HOIST_EXEMPT.items():
            hoist = getattr(GatewayOrchestrator, f"_hoist_{channel_type}")
            assert exempt & _self_attrs_assigned(hoist) == set(), channel_type

    def test_a_hoist_only_writes_its_own_channels_attributes(self):
        """A cross-write would make a one-channel restart mutate another channel."""
        others = _bootable_types()
        for channel_type in others:
            hoist = getattr(GatewayOrchestrator, f"_hoist_{channel_type}")
            foreign = {
                a
                for a in _self_attrs_assigned(hoist)
                for c in others
                if c != channel_type and a.startswith(f"_{c}_")
            }
            assert foreign == set(), f"_hoist_{channel_type} writes {foreign}"

    def test_init_no_longer_hoists_any_channel_attribute_itself(self):
        """__init__ delegates to the hoists; a re-added inline assignment is a fork.

        Two writers for one attribute is how a restart silently stops applying
        a field: ``restart_channel`` re-runs only the hoist. The ``_<channel>_client``
        mirrors are exempt -- ``restart_channel`` resets those itself.
        """
        assigned = _self_attrs_assigned(GatewayOrchestrator.__init__)
        prefixes = tuple(f"_{c}_" for c in _bootable_types())
        mirrors = {f"_{c}_client" for c in _bootable_types()}
        inline = sorted(a for a in assigned if a.startswith(prefixes) and a not in mirrors)
        assert inline == [], f"__init__ still hoists channel attributes inline: {inline}"

    def test_init_calls_exactly_one_hoist_per_bootable_channel(self):
        """A channel whose hoist is never called boots with no config at all."""
        src = inspect.getsource(GatewayOrchestrator.__init__)
        called = [
            node.func.attr
            for node in ast.walk(ast.parse(_dedent(src)))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr.startswith("_hoist_")
        ]
        assert sorted(called) == sorted(f"_hoist_{c}" for c in _bootable_types())
        assert len(called) == len(set(called))


# 2. restart_channel


class FakeTransport:
    """Stands in for the object a dispatcher's allow-list applier pushes at."""

    channel_type = "whatsapp"

    def __init__(self, allowed: list[str]) -> None:
        self.allowed = list(allowed)
        self.reconfigured: list[list[str]] = []
        # The real transport resolves its dispatcher through the bound inbound
        # callback; the registry cleanup walks transport -> dispatcher -> client.
        self.dispatcher: Any = None

    def reconfigure(self, section) -> None:
        self.allowed = list(section.allowed_wa_ids)
        self.reconfigured.append(self.allowed)


class FakeClient:
    def __init__(self, transport: FakeTransport) -> None:
        self.transport = transport
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _FakeDashboardState:
    """The two members of ``DashboardState`` a channel start publishes into."""

    def __init__(self) -> None:
        self.channel_transports: dict[str, Any] = {}

    def register_channel_transport(self, transport) -> None:
        self.channel_transports[transport.channel_type] = transport


class _Recorder:
    """A channel whose start factory behaves like the real three-object wiring."""

    def __init__(self) -> None:
        self.dispatcher = SimpleNamespace(transport=None, client=None)
        self.started: list[list[str]] = []
        self.clients: list[FakeClient] = []
        self.fail = False

    async def start(self, orch) -> FakeClient | None:
        if self.fail:
            raise RuntimeError("factory blew up")
        allowed = list(orch._cfg.whatsapp.allowed_wa_ids)
        self.started.append(allowed)
        transport = FakeTransport(allowed)
        client = FakeClient(transport)
        # The contract CHANNELS-C documented: the factory re-points the shared
        # dispatcher at the transport it just built, links the client, and
        # registers the transport for cross-surface delivery before connecting.
        dispatcher = SimpleNamespace(transport=transport, client=client)
        transport.dispatcher = dispatcher
        self.dispatcher = dispatcher
        state = getattr(orch, "dashboard_state", None)
        if state is not None and hasattr(state, "register_channel_transport"):
            state.register_channel_transport(transport)
        self.clients.append(client)
        return client


@pytest.fixture
def restartable(monkeypatch):
    """One bootable descriptor ('whatsapp') whose start factory is observable."""
    rec = _Recorder()
    desc = registry.ChannelDescriptor(
        channel_type="whatsapp",
        start=rec.start,
        boot_keys=frozenset({"enabled"}),
    )
    monkeypatch.setattr(gw, "builtin_channel_descriptors", lambda: (desc,))
    monkeypatch.setattr(gw, "_channel_transport_permitted", lambda member: True)
    monkeypatch.setattr(GatewayOrchestrator, "_badge_unready_channels", lambda self, descs: None)
    return rec


class TestRestartChannel:
    def _orch(self, rec, *, enabled: bool = True, allowed=("wa-1",)) -> GatewayOrchestrator:
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        orch._cfg = replace(
            orch._cfg,
            whatsapp=replace(orch._cfg.whatsapp, enabled=enabled, allowed_wa_ids=list(allowed)),
        )
        return orch

    def test_unknown_channel_is_refused(self, restartable):
        orch = self._orch(restartable)
        with pytest.raises(ValueError, match="not a restartable channel"):
            asyncio.run(orch.restart_channel("nosuchchannel"))

    def test_closes_the_previous_client_and_builds_a_new_one(self, restartable):
        orch = self._orch(restartable)
        old_transport = FakeTransport(["wa-old"])
        old = FakeClient(old_transport)
        orch._channel_handles["whatsapp"] = old
        restartable.dispatcher.transport = old_transport

        cfg = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-new"])
        with patch.object(cfg, "load_credentials", return_value={}):
            client = asyncio.run(orch.restart_channel("whatsapp", cfg=cfg))

        assert old.closed is True
        assert client is not None and client is not old
        assert orch._channel_handles["whatsapp"] is client

    def test_new_transport_is_built_from_the_reloaded_section(self, restartable):
        """The factory must see the RELOADED allow-list, not the boot-time one."""
        orch = self._orch(restartable, allowed=("wa-boot",))
        cfg = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-reloaded"])
        with patch.object(cfg, "load_credentials", return_value={}):
            asyncio.run(orch.restart_channel("whatsapp", cfg=cfg))

        assert restartable.started == [["wa-reloaded"]]
        # The section on the orchestrator is replaced too, because the factories
        # and the dispatchers they build read their options off ``orch._cfg``.
        assert orch._cfg.whatsapp.allowed_wa_ids == ["wa-reloaded"]

    def test_dispatcher_transport_is_repointed_at_the_new_transport(self, restartable):
        """Otherwise the live applier keeps pushing at the CLOSED transport.

        (See ``hotreload/requests/channels_c.md``: the applier no-ops on a None
        transport, so the dangerous state is a stale non-None one.)
        """
        orch = self._orch(restartable)
        old_transport = FakeTransport(["wa-old"])
        orch._channel_handles["whatsapp"] = FakeClient(old_transport)
        restartable.dispatcher.transport = old_transport

        cfg = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-new"])
        with patch.object(cfg, "load_credentials", return_value={}):
            client = asyncio.run(orch.restart_channel("whatsapp", cfg=cfg))

        assert restartable.dispatcher.transport is not old_transport
        assert restartable.dispatcher.transport is client.transport

        # And a push after the restart lands on the live transport.
        restartable.dispatcher.transport.reconfigure(SimpleNamespace(allowed_wa_ids=["wa-pushed"]))
        assert client.transport.allowed == ["wa-pushed"]
        assert old_transport.allowed == ["wa-old"]

    def test_a_channel_disabled_by_the_reload_ends_closed(self, restartable):
        orch = self._orch(restartable)
        old = FakeClient(FakeTransport([]))
        orch._channel_handles["whatsapp"] = old

        cfg = _cfg_with("whatsapp", enabled=False)
        with patch.object(cfg, "load_credentials", return_value={}):
            assert asyncio.run(orch.restart_channel("whatsapp", cfg=cfg)) is None

        assert old.closed is True
        assert "whatsapp" not in orch._channel_handles
        assert restartable.started == []

    def test_a_disabled_channel_drops_its_mirror_transport_registration(self, restartable):
        """The dashboard's mirror registry must not keep the closed client: a
        mirror send to a channel the reload turned off would otherwise go to a
        transport that is gone and be lost without a trace."""
        orch = self._orch(restartable)
        old = FakeClient(FakeTransport([]))
        orch._channel_handles["whatsapp"] = old
        orch.dashboard_state = SimpleNamespace(
            channel_transports={"whatsapp": old.transport, "discord": object()}
        )

        cfg = _cfg_with("whatsapp", enabled=False)
        with patch.object(cfg, "load_credentials", return_value={}):
            assert asyncio.run(orch.restart_channel("whatsapp", cfg=cfg)) is None

        assert "whatsapp" not in orch.dashboard_state.channel_transports
        assert "discord" in orch.dashboard_state.channel_transports, "only the restarted channel"

    def test_a_start_superseded_by_a_newer_close_is_discarded(self, restartable):
        """The connect runs outside the restart lock, so a disable's inline close
        (under that lock) lands while an older restart is still connecting instead
        of queuing behind it; that restart's client was built from a superseded
        document and must not be stored -- and what its factory published after
        the close (the transport registration, the legacy client mirror) is taken
        back too, or proactive replies would route into a closed transport."""
        orch = self._orch(restartable)
        orch.dashboard_state = _FakeDashboardState()
        orch._channel_handles["whatsapp"] = FakeClient(FakeTransport([]))
        cfg = _cfg_with("whatsapp", enabled=True)

        async def run():
            real_start = registry.start_channels

            async def close_then_start(*a, **k):
                # The disable lands while this start is still ahead of its
                # registration: the applier's close takes the lock (which must not
                # be held by the connect), pops nothing, and bumps the generation.
                async with orch._channel_restart_lock:
                    await orch._close_channel_locked("whatsapp")
                return await real_start(*a, **k)

            with (
                patch.object(registry, "start_channels", close_then_start),
                patch.object(cfg, "load_credentials", return_value={}),
            ):
                result = await finished(
                    orch.restart_channel("whatsapp", cfg=cfg), "restart_channel", timeout=5.0
                )
            assert result is None
            assert "whatsapp" not in orch._channel_handles
            assert restartable.clients and restartable.clients[-1].closed is True
            assert "whatsapp" not in orch.dashboard_state.channel_transports
            assert orch._whatsapp_client is None

        asyncio.run(run())

    def test_a_superseded_start_takes_back_only_its_own_publications(self, restartable):
        """A newer start may have published since; its registration stays."""
        orch = self._orch(restartable)
        orch.dashboard_state = _FakeDashboardState()
        cfg = _cfg_with("whatsapp", enabled=True)
        newer = FakeTransport(["wa-newer"])
        newer.dispatcher = SimpleNamespace(transport=newer, client=FakeClient(newer))

        async def run():
            real_start = registry.start_channels

            async def start_then_supersede(*a, **k):
                handles = await real_start(*a, **k)
                async with orch._channel_restart_lock:
                    await orch._close_channel_locked("whatsapp")
                orch.dashboard_state.register_channel_transport(newer)
                return handles

            with (
                patch.object(registry, "start_channels", start_then_supersede),
                patch.object(cfg, "load_credentials", return_value={}),
            ):
                assert (
                    await finished(
                        orch.restart_channel("whatsapp", cfg=cfg), "restart_channel", timeout=5.0
                    )
                    is None
                )
            assert orch.dashboard_state.channel_transports["whatsapp"] is newer
            assert orch._whatsapp_client is None
            assert restartable.clients[-1].closed is True

        asyncio.run(run())

    def test_a_governance_deny_ends_closed_without_starting(self, restartable, monkeypatch):
        monkeypatch.setattr(gw, "_channel_transport_permitted", lambda member: False)
        orch = self._orch(restartable)
        cfg = _cfg_with("whatsapp", enabled=True)
        with patch.object(cfg, "load_credentials", return_value={}):
            assert asyncio.run(orch.restart_channel("whatsapp", cfg=cfg)) is None
        assert restartable.started == []

    def test_a_close_that_raises_does_not_stop_the_restart(self, restartable):
        orch = self._orch(restartable)

        class Angry(FakeClient):
            async def close(self) -> None:
                raise RuntimeError("close failed")

        orch._channel_handles["whatsapp"] = Angry(FakeTransport([]))
        cfg = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-new"])
        with patch.object(cfg, "load_credentials", return_value={}):
            client = asyncio.run(orch.restart_channel("whatsapp", cfg=cfg))
        assert client is not None
        assert restartable.started == [["wa-new"]]

    def test_cfg_defaults_to_the_watcher_snapshot(self, restartable):
        """No explicit cfg: the primed snapshot is what gets hoisted."""
        orch = self._orch(restartable, allowed=("wa-boot",))
        primed = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-primed"])
        with patch.object(primed, "load_credentials", return_value={}):
            live.watch().prime(primed)
            asyncio.run(orch.restart_channel("whatsapp"))
        assert restartable.started == [["wa-primed"]]


# 3. boot-key vs live-key discrimination


async def _apply(orch, change):
    """Run the applier the way the watcher does, then wait for the reconnect it
    scheduled off the cycle lock -- what a test needs to observe the restart."""
    await orch._on_channel_config_change(change)
    await orch.channel_restarts_settled()


class TestBootKeyVsLiveKey:
    def test_changed_boot_keys_matches_on_the_first_segment_under_the_section(self):
        desc = registry.ChannelDescriptor(
            channel_type="telegram", boot_keys=frozenset({"bot_token", "accounts"})
        )
        assert registry.changed_boot_keys(desc, {"telegram.bot_token"}) == frozenset({"bot_token"})
        # Nested leaf under a boot key still counts.
        assert registry.changed_boot_keys(desc, {"telegram.accounts.main.token"}) == frozenset(
            {"accounts"}
        )
        # A live field of the same section, and another section entirely.
        assert registry.changed_boot_keys(desc, {"telegram.allowed_user_ids"}) == frozenset()
        assert registry.changed_boot_keys(desc, {"discord.bot_token"}) == frozenset()

    def test_every_bootable_descriptor_declares_boot_keys(self):
        bare = [
            d.channel_type
            for d in registry.bootable(builtin_channel_descriptors())
            if not d.boot_keys
        ]
        assert bare == [], f"bootable channels with no boot_keys (never restart): {bare}"

    def test_slack_declares_none_because_its_lifecycle_is_host_managed(self):
        slack = next(d for d in builtin_channel_descriptors() if d.channel_type == "slack")
        assert slack.start is None
        assert slack.boot_keys == frozenset()

    def _orch_with_recorder(self, restartable):
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        calls: list[tuple[str, object]] = []

        async def fake_restart(channel_type, *, cfg=None):
            calls.append((channel_type, cfg))
            return None

        orch.restart_channel = fake_restart  # type: ignore[method-assign]
        return orch, calls

    def test_a_boot_key_change_restarts_the_channel(self, restartable):
        orch, calls = self._orch_with_recorder(restartable)
        cfg = _cfg_with("whatsapp", enabled=False)
        asyncio.run(_apply(orch, _change(cfg, "whatsapp.enabled")))
        assert [c[0] for c in calls] == ["whatsapp"]
        # Rebuilt from the watcher's current snapshot, never the scheduling change.
        assert calls[0][1] is None

    def test_a_live_key_change_leaves_the_transport_alone(self, restartable):
        orch, calls = self._orch_with_recorder(restartable)
        cfg = _cfg_with("whatsapp", allowed_wa_ids=["wa-9"])
        asyncio.run(_apply(orch, _change(cfg, "whatsapp.allowed_wa_ids", "whatsapp.dm_policy")))
        assert calls == []

    def test_a_mixed_change_restarts_once(self, restartable):
        orch, calls = self._orch_with_recorder(restartable)
        cfg = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-9"])
        asyncio.run(_apply(orch, _change(cfg, "whatsapp.enabled", "whatsapp.allowed_wa_ids")))
        assert [c[0] for c in calls] == ["whatsapp"]

    def test_the_applier_returns_before_the_reconnect_finishes(self, restartable):
        """The reconnect runs off the watcher's cycle lock: a transport whose
        connect hangs must not hold up the dispatch (and so every save's
        ``refresh_now``) for its timeout."""
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        release = asyncio.Event()
        started = asyncio.Event()

        async def hanging_restart(channel_type, *, cfg=None):
            started.set()
            await release.wait()

        orch.restart_channel = hanging_restart  # type: ignore[method-assign]

        async def run():
            cfg = _cfg_with("whatsapp", enabled=False)
            await finished(
                orch._on_channel_config_change(_change(cfg, "whatsapp.enabled")),
                "on_channel_config_change",
                timeout=1,
            )
            await await_until(started, timeout=1)
            assert orch._channel_restart_tasks, "the reconnect is tracked while in flight"
            release.set()
            await orch.channel_restarts_settled()
            assert not orch._channel_restart_tasks

        asyncio.run(run())

    def test_a_degraded_section_restarts_nothing(self, restartable):
        """A section the loader discarded diffs that channel's boot keys against
        DEFAULTS; restarting from it would disable the channel. The deferral is
        per section: a sibling's degradation spares only the sibling, and the
        whole-config flag on its own gates nothing -- the watcher never dispatches
        a document that is torn NOW, so on a dispatched change that flag is the
        loader's process-long memory of a tear that has since been repaired."""
        from dataclasses import replace

        orch, calls = self._orch_with_recorder(restartable)
        own = replace(
            _cfg_with("whatsapp", enabled=False), _degraded_sections=frozenset({"whatsapp"})
        )
        with pytest.raises(live.ConfigDeferred) as deferred:
            asyncio.run(_apply(orch, _change(own, "whatsapp.enabled")))
        assert calls == []
        assert deferred.value.paths == frozenset({"whatsapp.enabled"})
        sibling = replace(
            _cfg_with("whatsapp", enabled=False), _degraded_sections=frozenset({"discord"})
        )
        asyncio.run(_apply(orch, _change(sibling, "whatsapp.enabled")))
        assert [c[0] for c in calls] == ["whatsapp"]
        repaired = replace(
            _cfg_with("whatsapp", enabled=False),
            _degraded_sections=frozenset({"*", "*config.json"}),
        )
        asyncio.run(_apply(orch, _change(repaired, "whatsapp.enabled")))
        assert [c[0] for c in calls] == ["whatsapp", "whatsapp"]

    def test_the_old_client_is_closed_before_the_dispatch_returns(self, restartable):
        """Disabling a channel must close inbound access when the save answers,
        not when the reconnect task gets around to it: the CLOSE is inline and
        bounded; only the reconnect is asynchronous."""
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        old = FakeClient(FakeTransport([]))
        orch._channel_handles["whatsapp"] = old
        release = asyncio.Event()

        async def hanging_restart(channel_type, *, cfg=None):
            await release.wait()

        orch.restart_channel = hanging_restart  # type: ignore[method-assign]

        async def run():
            cfg = _cfg_with("whatsapp", enabled=False)
            await orch._on_channel_config_change(_change(cfg, "whatsapp.enabled"))
            assert old.closed is True, "closed before the dispatch returned"
            assert "whatsapp" not in orch._channel_handles
            release.set()
            await orch.channel_restarts_settled()

        asyncio.run(run())

    def test_the_mirror_registration_is_dropped_before_the_dispatch_returns(self, restartable):
        """A save handler awaits the dispatch and answers; the next request must
        not be handed the client that is about to be closed -- so the mirror
        registry loses it synchronously, not when the reconnect task gets around
        to it."""
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        release = asyncio.Event()

        async def hanging_restart(channel_type, *, cfg=None):
            await release.wait()

        orch.restart_channel = hanging_restart  # type: ignore[method-assign]
        orch.dashboard_state = SimpleNamespace(
            channel_transports={"whatsapp": object(), "discord": object()}
        )

        async def run():
            cfg = _cfg_with("whatsapp", enabled=False)
            await orch._on_channel_config_change(_change(cfg, "whatsapp.enabled"))
            assert "whatsapp" not in orch.dashboard_state.channel_transports
            assert "discord" in orch.dashboard_state.channel_transports
            release.set()
            await orch.channel_restarts_settled()

        asyncio.run(run())

    def test_a_change_before_the_boot_loop_is_deferred_not_dropped(self, restartable):
        """The watcher is armed at dashboard init, several awaited steps before the
        transports start, so a CLI write in that window is a real path: it must
        not restart a channel that has not booted, and it must not be lost. The
        applier hands it to the watcher as a deferral, never as a replay of its
        own -- a replay outside ``_apply_one`` skips the degraded check and a
        torn document would then raise straight out of the boot loop."""
        orch, calls = self._orch_with_recorder(restartable)
        orch._channel_transports_started = False
        cfg = _cfg_with("whatsapp", enabled=True)
        with pytest.raises(live.ConfigDeferred) as info:
            asyncio.run(_apply(orch, _change(cfg, "whatsapp.enabled")))
        assert calls == []
        # Empty paths: the watcher falls back to every changed path under the
        # subscription's prefixes, so consecutive writes union in its stale table.
        assert info.value.paths == frozenset()

    def test_the_watcher_retries_the_deferred_change_once_transports_are_up(self, restartable):
        """Drive the deferral through the real watcher: the stale entry it records
        is retried on a later tick against the CURRENT snapshot, and that retry --
        the first one after the boot loop flips the flag -- performs the restart
        the boot-window edit asked for."""
        orch, calls = self._orch_with_recorder(restartable)
        orch._channel_transports_started = False
        w = live.ConfigWatch()
        sub = w.subscribe(
            "whatsapp",
            "discord",
            callback=orch._on_channel_config_change,
            name="channel_restart",
        )
        first = _cfg_with("whatsapp", enabled=True)
        second = _cfg_with("discord", enabled=False)
        w.prime(second)

        async def run():
            await w._apply_one(sub, _change(first, "whatsapp.enabled"))
            await w._apply_one(sub, _change(second, "discord.enabled"))
            assert calls == [], "nothing restarts before the transports are up"
            ((_, missed),) = [v for k, v in w._stale.items() if k == id(sub)]
            assert missed == frozenset({"whatsapp.enabled", "discord.enabled"})
            # What the boot loop does right after registry.start_channels returns.
            orch._channel_transports_started = True
            await w._retry_stale(second)
            await orch.channel_restarts_settled()

        asyncio.run(run())
        assert [c[0] for c in calls] == ["whatsapp"], "only the bootable channel in this fixture"
        # Rebuilt from the watcher's current snapshot, never the scheduling change.
        assert calls[0][1] is None
        assert not w._stale

    def test_the_boot_start_adopts_the_watcher_snapshot_for_channel_sections(
        self, restartable, monkeypatch
    ):
        """A live-field edit (an allow-list revocation) that lands between the
        watcher arming and the transports starting reaches no channel applier --
        the transport does not exist yet -- and the pending replay only re-runs
        boot-key restarts. The boot start must therefore build each channel from
        the watcher's CURRENT snapshot, not from the document loaded at
        construction, or the revoked sender is admitted until the next edit."""
        from dataclasses import replace

        orch = _make_orchestrator()
        orch._cfg = replace(
            orch._cfg, whatsapp=replace(orch._cfg.whatsapp, enabled=True, allowed_wa_ids=["wa-old"])
        )
        snap = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-new"])
        monkeypatch.setattr(gw.live, "snapshot", lambda: snap)
        monkeypatch.setattr(type(snap), "load_credentials", lambda self, **kw: {})
        asyncio.run(orch._start_channel_transports())
        assert restartable.started == [["wa-new"]], "built from the snapshot, not the boot copy"
        assert orch._cfg.whatsapp.allowed_wa_ids == ["wa-new"]

    def test_a_revocation_landing_after_the_census_still_reaches_the_channel_start(
        self, restartable, monkeypatch
    ):
        """Channels start one after another and a connect can take seconds. A
        revocation that lands after the boot census (while an earlier channel is
        connecting) has no applier yet for a channel that is not constructed, so
        the start loop re-reads the snapshot immediately before EACH start. The
        snapshot here advances between the census read and the start read."""
        from dataclasses import replace

        orch = _make_orchestrator()
        orch._cfg = replace(
            orch._cfg, whatsapp=replace(orch._cfg.whatsapp, enabled=True, allowed_wa_ids=["wa-old"])
        )
        at_census = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-old", "wa-revoked"])
        at_start = _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-old"])
        reads = iter([at_census])
        monkeypatch.setattr(gw.live, "snapshot", lambda: next(reads, at_start))
        monkeypatch.setattr(type(at_start), "load_credentials", lambda self, **kw: {})
        asyncio.run(orch._start_channel_transports())
        assert restartable.started == [["wa-old"]], "the start read, not the census read, wins"

    def test_the_boot_start_keeps_the_boot_copy_when_the_snapshot_is_degraded(
        self, restartable, monkeypatch
    ):
        from dataclasses import replace

        orch = _make_orchestrator()
        orch._cfg = replace(
            orch._cfg, whatsapp=replace(orch._cfg.whatsapp, enabled=True, allowed_wa_ids=["wa-old"])
        )
        orch._hoist_whatsapp(orch._cfg, {})  # the constructor's hoist of the boot copy

        def _start_from(degraded: set[str]) -> None:
            restartable.started.clear()
            snap = replace(
                _cfg_with("whatsapp", enabled=True, allowed_wa_ids=["wa-new"]),
                _degraded_sections=frozenset(degraded),
            )
            monkeypatch.setattr(gw.live, "snapshot", lambda snap=snap: snap)
            monkeypatch.setattr(type(snap), "load_credentials", lambda self, **kw: {})
            orch._channel_transports_started = False
            asyncio.run(orch._start_channel_transports())

        _start_from({"whatsapp"})
        assert restartable.started == [["wa-old"]], "a discarded section never widens the roster"
        # The whole-config flag alone is the loader's memory of a repaired tear:
        # the snapshot never carries a torn document's defaults (the watcher keeps
        # the previous values while the file does not parse), so it is adopted.
        _start_from({"*", "*config.json"})
        assert restartable.started == [["wa-new"]]

    def test_the_boot_loop_flips_the_flag_after_starting_and_replays_nothing_itself(self):
        """Pin the shape of the real boot loop: the flag flips after start_channels
        returns, and the boot loop never calls the applier directly -- a deferred
        change reaches it only through the watcher, whose ``_apply_one`` is the
        one place the degraded check and the stale retry live."""
        import inspect

        src = inspect.getsource(gw.GatewayOrchestrator._start_channel_transports)
        started = src.index("self._channel_transports_started = True")
        assert src.index("registry.start_channels(") < started
        assert "_on_channel_config_change(" not in src

    def test_one_channel_failing_does_not_skip_the_others(self, monkeypatch):
        descs = (
            registry.ChannelDescriptor(
                channel_type="whatsapp", start=_Recorder().start, boot_keys=frozenset({"enabled"})
            ),
            registry.ChannelDescriptor(
                channel_type="discord", start=_Recorder().start, boot_keys=frozenset({"enabled"})
            ),
        )
        monkeypatch.setattr(gw, "builtin_channel_descriptors", lambda: descs)
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        seen: list[str] = []

        async def fake_restart(channel_type, *, cfg=None):
            seen.append(channel_type)
            if channel_type == "whatsapp":
                raise RuntimeError("nope")
            return None

        orch.restart_channel = fake_restart  # type: ignore[method-assign]
        asyncio.run(
            orch._on_channel_config_change(
                _change(KiroCrewConfig(), "whatsapp.enabled", "discord.enabled")
            )
        )
        assert seen == ["whatsapp", "discord"]


# 4. the Slack applier


class TestSlackApplierReconciles:
    def _orch(self) -> GatewayOrchestrator:
        orch = _make_orchestrator()
        orch._tracking_channels = {"C_OLD"}
        orch._open_channels = {"C_OPEN_OLD"}
        return orch

    @pytest.mark.parametrize(
        "changed", ["slack.channels", "slack.channels.C1.agent", "slack.reactions"]
    )
    def test_only_channel_reloads_retire_stale_marks(self, changed):
        from kiro_crew.config.loader import config_path

        orch = self._orch()
        path = config_path()
        doc = {"slack": {"channels": {"C1": {"agent": "research", "shared_agent": "other"}}}}
        path.write_text(json.dumps(doc), encoding="utf-8")
        # The first load of a new file rewrites it once through the locked writer,
        # which deletes the stale mark. Put it back the way a hand edit would.
        KiroCrewConfig.load()
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["slack"]["channels"]["C1"]["shared_agent"] = "other"
        path.write_text(json.dumps(doc), encoding="utf-8")
        cfg = KiroCrewConfig.load()
        live.watch().prime(cfg)
        assert (
            "shared_agent"
            in json.loads(path.read_text(encoding="utf-8"))["slack"]["channels"]["C1"]
        )

        asyncio.run(orch._on_slack_config_change(_change(cfg, changed)))

        entry = json.loads(path.read_text(encoding="utf-8"))["slack"]["channels"]["C1"]
        assert ("shared_agent" not in entry) == changed.startswith("slack.channels")
        assert entry["agent"] == "research"

    def test_a_degraded_channel_reload_does_not_retire_marks(self):
        from kiro_crew.config.loader import config_path

        orch = self._orch()
        path = config_path()
        path.write_text(
            '{"slack":{"channels":{"C1":{"agent":"B","shared_agent":"A"}}}}', encoding="utf-8"
        )
        before = path.read_bytes()
        cfg = _cfg_with("slack", degraded=frozenset({"slack"}))
        with pytest.raises(live.ConfigDeferred):
            asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.channels")))
        assert path.read_bytes() == before

    def test_a_retire_write_does_not_make_the_watcher_write_again(self):
        from kiro_crew.config.loader import config_path

        orch = self._orch()
        path = config_path()
        path.write_text(
            '{"slack":{"channels":{"C1":{"agent":"A","shared_agent":"A"}}}}', encoding="utf-8"
        )
        watcher = live.watch()
        watcher.prime(KiroCrewConfig.load())
        watcher.subscribe("slack", callback=orch._on_slack_config_change)
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["slack"]["channels"]["C1"]["agent"] = "B"
        path.write_text(json.dumps(doc), encoding="utf-8")

        async def reload_twice():
            assert await watcher.refresh_now() is not None
            assert (
                "shared_agent"
                not in json.loads(path.read_text(encoding="utf-8"))["slack"]["channels"]["C1"]
            )
            before, mtime = path.read_bytes(), path.stat().st_mtime_ns
            await watcher.refresh_now()
            assert path.read_bytes() == before
            assert path.stat().st_mtime_ns == mtime

        asyncio.run(reload_twice())

    def test_tracking_channels_are_reconciled_in_place(self, monkeypatch):
        orch = self._orch()
        tracked = orch._tracking_channels
        pushed: list[set[str]] = []
        monkeypatch.setattr(slack_handler, "set_tracking_channels", pushed.append)
        cfg = _cfg_with("slack", tracking_channels=[{"channel_id": "C_NEW"}, {"nope": 1}, "junk"])
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.tracking_channels")))
        # Same set object -- the Slack-native modal edits this one.
        assert orch._tracking_channels is tracked
        assert tracked == {"C_NEW"}
        assert pushed == [{"C_NEW"}]

    def test_open_channels_are_reconciled_in_place(self, monkeypatch):
        orch = self._orch()
        opened = orch._open_channels
        pushed: list[set[str]] = []
        monkeypatch.setattr(slack_handler, "set_open_channels", pushed.append)
        cfg = _cfg_with("slack", open_channels=["C_OPEN_NEW"])
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.open_channels")))
        assert orch._open_channels is opened
        assert opened == {"C_OPEN_NEW"}
        assert pushed == [{"C_OPEN_NEW"}]

    def test_a_degraded_slack_section_keeps_the_previous_sets(self, monkeypatch):
        """A discarded ``slack`` section holds DEFAULTS, and DM supervision or the
        open-channel set must never be rebuilt from those. The whole-config flag
        on its own does not gate the applier: the watcher never dispatches a
        document that is torn NOW, so on a dispatched change that flag is the
        loader's process-long memory of a tear that has since been repaired."""
        orch = self._orch()
        pushed: list[set[str]] = []
        monkeypatch.setattr(slack_handler, "set_tracking_channels", pushed.append)
        repaired = _cfg_with(
            "slack",
            degraded=frozenset({"*", "*config.json"}),
            tracking_channels=[{"channel_id": "C_REPAIRED"}],
            open_channels=["C_OPEN_REPAIRED"],
        )
        asyncio.run(
            orch._on_slack_config_change(
                _change(repaired, "slack.tracking_channels", "slack.open_channels")
            )
        )
        assert orch._tracking_channels == {"C_REPAIRED"}
        assert orch._open_channels == {"C_OPEN_REPAIRED"}
        orch._tracking_channels, orch._open_channels, pushed[:] = {"C_OLD"}, {"C_OPEN_OLD"}, []
        cfg = _cfg_with(
            "slack",
            degraded=frozenset({"slack"}),
            tracking_channels=[{"channel_id": "C_NEW"}],
            open_channels=["C_OPEN_NEW"],
        )
        with pytest.raises(live.ConfigDeferred) as deferred:
            asyncio.run(
                orch._on_slack_config_change(
                    _change(cfg, "slack.tracking_channels", "slack.open_channels")
                )
            )
        assert orch._tracking_channels == {"C_OLD"}
        assert orch._open_channels == {"C_OPEN_OLD"}
        assert pushed == []
        # The refused paths are handed back for retry, never silently dropped.
        assert deferred.value.paths == {"slack.tracking_channels", "slack.open_channels"}

    def test_widening_an_authorization_set_is_audited(self, monkeypatch):
        audited: list[dict] = []
        monkeypatch.setattr(
            gw, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
        )
        monkeypatch.setattr(slack_handler, "set_open_channels", lambda ids: None)
        orch = self._orch()
        cfg = _cfg_with("slack", open_channels=["C_OPEN_NEW"])
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.open_channels")))
        rows = [a for a in audited if a.get("operation") == "slack.authorization_config_change"]
        assert [r["outcome"] for r in rows] == ["allowed"]
        assert rows[0]["resources"] == "slack.open_channels"

    def test_a_live_field_change_alone_is_not_audited_as_authorization(self, monkeypatch):
        audited: list[dict] = []
        monkeypatch.setattr(
            gw, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
        )
        orch = self._orch()
        cfg = _cfg_with("slack")
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.reactions")))
        assert [
            a for a in audited if a.get("operation") == "slack.authorization_config_change"
        ] == []

    def test_no_slack_restart_and_no_session_teardown(self, monkeypatch):
        """Slack's socket is host-managed: the applier must not touch it."""
        orch = self._orch()
        orch._channel_handles["whatsapp"] = FakeClient(FakeTransport([]))
        restarts: list[str] = []

        async def boom(channel_type, *, cfg=None):
            restarts.append(channel_type)

        orch.restart_channel = boom  # type: ignore[method-assign]
        monkeypatch.setattr(slack_handler, "set_open_channels", lambda ids: None)
        monkeypatch.setattr(slack_handler, "set_tracking_channels", lambda ids: None)
        cfg = _cfg_with("slack", open_channels=["C_X"], tracking_channels=[{"channel_id": "C_Y"}])
        asyncio.run(
            orch._on_slack_config_change(
                _change(cfg, "slack.open_channels", "slack.tracking_channels")
            )
        )
        assert restarts == []
        assert set(orch._channel_handles) == {"whatsapp"}
        assert orch._channel_handles["whatsapp"].closed is False

    def test_observe_registration_follows_the_new_activations(self):
        from kiro_crew.config.loader import ACTIVATION_OBSERVE

        class FakeHistory:
            def __init__(self) -> None:
                self._observe_channels = {"C_STALE"}

            def set_observe(self, ch_id: str) -> None:
                self._observe_channels.add(ch_id)

            def unset_observe(self, ch_id: str) -> None:
                self._observe_channels.discard(ch_id)

        orch = self._orch()
        history = FakeHistory()
        orch.channel_history = history
        cfg = _cfg_with("slack")
        cfg.slack_channels = {
            "C_WATCH": SimpleNamespace(activation=ACTIVATION_OBSERVE),
            "C_MENTION": SimpleNamespace(activation="mention"),
        }
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.channels")))
        assert history._observe_channels == {"C_WATCH"}

    def test_observe_caps_are_pushed_to_the_live_history(self):
        class FakeHistory:
            def __init__(self) -> None:
                self._observe_channels: set[str] = set()
                self._observe_max_entries = 1
                self._observe_ttl_secs = 1

        orch = self._orch()
        history = FakeHistory()
        orch.channel_history = history
        cfg = replace(KiroCrewConfig(), observe_max_messages=250, observe_ttl_hours=3.0)
        asyncio.run(
            orch._on_slack_config_change(
                _change(cfg, "slack.observe_max_messages", "slack.observe_ttl_hours")
            )
        )
        assert (history._observe_max_entries, history._observe_ttl_secs) == (250, 10800)

    def test_observe_caps_prefer_the_historys_own_setter(self):
        class FakeHistory:
            def __init__(self) -> None:
                self._observe_channels: set[str] = set()
                self.calls: list[tuple[int, int]] = []

            def set_observe_limits(self, max_entries: int, ttl_secs: int) -> None:
                self.calls.append((max_entries, ttl_secs))

        orch = self._orch()
        history = FakeHistory()
        orch.channel_history = history
        cfg = replace(KiroCrewConfig(), observe_max_messages=99, observe_ttl_hours=1.0)
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.observe_ttl_hours")))
        assert history.calls == [(99, 3600)]

    def test_allowed_enterprise_ids_change_reloads_the_validated_allowlist(self, monkeypatch):
        from kiro_crew.slack import enterprise as slack_enterprise

        called: list[bool] = []
        monkeypatch.setattr(
            slack_enterprise, "reload_allowed_team_ids", lambda: called.append(True)
        )
        orch = self._orch()
        orch._slack_enabled = True
        cfg = _cfg_with("slack", allowed_enterprise_ids=["T123"])
        asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.allowed_enterprise_ids")))
        assert called == [True]

    def test_the_applier_is_subscribed_on_the_process_watcher(self):
        orch = _make_orchestrator()
        names = {s.name for s in orch._config_subs}
        assert names == {
            "GatewayOrchestrator.channel_restart",
            "GatewayOrchestrator.slack",
            "GatewayOrchestrator.default_agent",
            "GatewayOrchestrator.session_environments",
            "GatewayOrchestrator.mcp_subscriptions",
            "GatewayOrchestrator.channel_servers",
            # The declared YOLO grant, followed in every gateway mode.
            "agent.dangerously_skip_permissions",
            # One per part a setting restarts alone (``part_restarters``).
            *(f"component.{name}" for name in part_restarters.RESTARTERS),
        }


class TestPhaseEmojisFollowConfig:
    def test_a_reactions_change_rebuilds_the_table_in_place(self):
        table = slack_handler.phase_emojis()
        before = dict(table)
        phase = next(iter(before))
        orch = _make_orchestrator()
        orch._tracking_channels = set()
        orch._open_channels = set()
        try:
            cfg = _cfg_with("slack", reactions={phase: "rocket"})
            asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.reactions")))
            # Same object: the reaction controllers hold the table, not a copy.
            assert slack_handler.phase_emojis() is table
            assert table[phase] == "rocket"
        finally:
            slack_handler.refresh_phase_emojis(None)
        assert slack_handler.phase_emojis() == before

    def test_a_null_override_suppresses_that_phase(self):
        table = slack_handler.phase_emojis()
        phase = next(iter(table))
        try:
            assert slack_handler.refresh_phase_emojis({phase: None}) == []
            assert slack_handler.phase_emojis()[phase] is None
        finally:
            slack_handler.refresh_phase_emojis(None)

    def test_unknown_keys_are_reported_not_applied(self):
        try:
            unknown = slack_handler.refresh_phase_emojis({"not_a_phase": "rocket"})
            assert unknown == ["not_a_phase"]
            assert "not_a_phase" not in slack_handler.phase_emojis()
        finally:
            slack_handler.refresh_phase_emojis(None)


# 5. enterprise allowlist reload


class TestReloadAllowedTeamIds:
    @pytest.fixture(autouse=True)
    def _isolate(self, monkeypatch):
        from kiro_crew.slack import enterprise as ent

        monkeypatch.setattr(ent, "_validated_team_id", "", raising=False)
        monkeypatch.setattr(ent, "_validated_enterprise_id", "", raising=False)
        monkeypatch.setattr(ent, "_allowed_team_ids", set(), raising=False)
        monkeypatch.setattr(ent, "_allowlist_configured", False, raising=False)
        self.audited: list[dict] = []
        monkeypatch.setattr(
            ent, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: self.audited.append(kw))
        )
        self.ent = ent

    def _rows(self, operation: str) -> list[dict]:
        return [a for a in self.audited if a.get("operation") == operation]

    def test_a_reload_before_validation_still_applies_the_configured_allowlist(self, monkeypatch):
        """Before ``validate_enterprise()`` runs the module is default-open; an
        operator's write must still narrow it, or a reload in that state admits
        every workspace while the dashboard reports the allowlist saved."""
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: ({"T_CHILD"}, ""))
        assert self.ent.reload_allowed_team_ids() is False
        assert self.ent._allowlist_configured is True
        assert self.ent._allowed_team_ids == {"T_CHILD"}, "no validated id to add yet"
        assert [r["outcome"] for r in self._rows("slack.allowed_team_ids_reload")] == ["allowed"]
        # An empty configured list before validation is still "nothing configured".
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: (set(), ""))
        assert self.ent.reload_allowed_team_ids() is False
        assert self.ent._allowlist_configured is False

    def test_reload_re_runs_the_validated_read_not_a_raw_load(self, monkeypatch):
        monkeypatch.setattr(self.ent, "_validated_team_id", "T_VALID", raising=False)
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: ({"T_CHILD"}, ""))
        assert self.ent.reload_allowed_team_ids() is False
        assert self.ent._allowed_team_ids == {"T_VALID", "T_CHILD"}
        assert self.ent._allowlist_configured is True
        assert [r["outcome"] for r in self._rows("slack.allowed_team_ids_reload")] == ["allowed"]

    def test_a_degraded_read_fails_closed_and_admits_nothing(self, monkeypatch):
        monkeypatch.setattr(self.ent, "_validated_team_id", "T_VALID", raising=False)
        monkeypatch.setattr(self.ent, "_allowed_team_ids", {"T_VALID"}, raising=False)
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: (None, "unreadable"))
        assert self.ent.reload_allowed_team_ids() is True
        # Not even the validated team_id: that is the question the allowlist answers.
        assert self.ent._allowed_team_ids == set()
        assert self.ent._allowlist_configured is True
        rows = self._rows("slack.allowed_team_ids_reload")
        assert [r["outcome"] for r in rows] == ["denied"]
        assert rows[0]["error"] == "config_load_degraded_fail_closed"

    def test_a_raising_read_also_fails_closed(self, monkeypatch):
        monkeypatch.setattr(self.ent, "_validated_team_id", "T_VALID", raising=False)

        def boom():
            raise RuntimeError("disk gone")

        monkeypatch.setattr(self.ent, "_read_allowlist", boom)
        assert self.ent.reload_allowed_team_ids() is True
        assert self.ent._allowed_team_ids == set()

    def test_an_unconfigured_allowlist_stays_default_open(self, monkeypatch):
        monkeypatch.setattr(self.ent, "_validated_team_id", "T_VALID", raising=False)
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: (set(), ""))
        assert self.ent.reload_allowed_team_ids() is False
        assert self.ent._allowlist_configured is False
        assert self.ent._allowed_team_ids == {"T_VALID"}

    def test_a_narrowing_write_takes_effect_without_a_restart(self, monkeypatch):
        monkeypatch.setattr(self.ent, "_validated_team_id", "T_VALID", raising=False)
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: ({"T_A", "T_B"}, ""))
        self.ent.reload_allowed_team_ids()
        assert "T_B" in self.ent._allowed_team_ids
        monkeypatch.setattr(self.ent, "_read_allowlist", lambda: ({"T_A"}, ""))
        self.ent.reload_allowed_team_ids()
        assert self.ent._allowed_team_ids == {"T_VALID", "T_A"}


# 6. channel_restart_required + the WhatsApp saver flag


class TestChannelRestartRequired:
    def test_a_restart_marked_field_requires_a_restart(self):
        from kiro_crew.config.schema import requires_restart

        assert requires_restart("slack.transport") is True
        assert channel_restart_required("slack", ["transport"]) is True

    def test_a_live_field_does_not(self):
        assert channel_restart_required("slack", ["open_channels"]) is False
        assert channel_restart_required("discord", ["reactions_enabled"]) is False
        assert channel_restart_required("whatsapp", ["session_folder"]) is False

    def test_a_connection_field_is_applied_in_process_so_it_is_not_marked(self):
        """``restart_channel`` applies these, so the schema must not claim otherwise."""
        for section, field in (
            ("whatsapp", "enabled"),
            ("telegram", "bot_token"),
            ("discord", "bot_token"),
            ("wecom", "ws_url"),
        ):
            assert channel_restart_required(section, [field]) is False, f"{section}.{field}"

    def test_an_inert_field_promises_no_restart(self):
        """``whatsapp.db_path`` moves nothing: the device store always opens at
        ``<data home>/whatsapp/session.db``, so a save of it is not a restart."""
        from kiro_crew.config.schema import requires_restart

        assert requires_restart("whatsapp.db_path") is False
        assert channel_restart_required("whatsapp", ["db_path"]) is False

    def test_a_mixed_save_requires_a_restart_if_any_field_does(self):
        assert channel_restart_required("slack", ["open_channels", "transport"]) is True

    def test_an_env_write_always_requires_a_restart(self):
        assert channel_restart_required("whatsapp", [], env_updates={"WA_TOKEN": "x"}) is True
        assert channel_restart_required("slack", ["open_channels"], env_updates={"X": "1"}) is True

    def test_an_empty_save_requires_nothing(self):
        assert channel_restart_required("whatsapp", []) is False

    def test_the_answer_comes_from_the_schema_not_a_hand_list(self, monkeypatch):
        import kiro_crew.config.schema as schema

        monkeypatch.setattr(
            schema, "_RESTART_PATHS", frozenset({"whatsapp.dm_policy"}), raising=False
        )
        assert channel_restart_required("whatsapp", ["dm_policy"]) is True
        assert channel_restart_required("whatsapp", ["session_folder"]) is False

    def test_the_schema_is_the_only_answer(self):
        """No per-channel fallback table exists: a second list is a second place to drift.

        The helper consults ``config.schema.requires_restart`` and nothing else, so
        the module carries no ``LIVE_RELOAD_FIELDS`` / ``_FALLBACK_*`` tables and the
        import is unconditional rather than guarded.
        """
        from kiro_crew.config.schema import requires_restart
        from kiro_crew.dashboard import channel_folders

        for name in ("LIVE_RELOAD_FIELDS", "_FALLBACK_LIVE_FIELDS", "_FALLBACK_BOOT_FIELDS"):
            assert not hasattr(channel_folders, name), name
        assert channel_folders.requires_restart is requires_restart


class TestWhatsappSaverFlagIsPerField:
    def test_the_saver_asks_the_helper_rather_than_answering_True(self):
        """The bug this replaced: an unconditional ``restart_required: True``."""
        src = inspect.getsource(
            __import__(
                "kiro_crew.dashboard.handlers.whatsapp_setup", fromlist=["whatsapp_config_save"]
            ).whatsapp_config_save
        )
        assert 'channel_restart_required("whatsapp", body.keys())' in src
        assert '"restart_required": True' not in src

    def test_a_folder_only_save_reports_no_restart(self):
        assert channel_restart_required("whatsapp", ["session_folder"]) is False

    def test_the_flag_varies_with_the_saved_fields(self, monkeypatch):
        import kiro_crew.config.schema as schema

        monkeypatch.setattr(
            schema, "_RESTART_PATHS", frozenset({"whatsapp.enabled"}), raising=False
        )
        assert channel_restart_required("whatsapp", ["session_folder"]) is False
        assert channel_restart_required("whatsapp", ["enabled"]) is True
        assert channel_restart_required("whatsapp", ["session_folder", "enabled"]) is True


# 4. .env credential change -> channel restart


def _cred_descriptors() -> tuple[registry.ChannelDescriptor, ...]:
    """A bootable channel WITH credentials ('telegram') plus host-managed Slack.

    telegram's ``credentials`` names ``TELEGRAM_BOT_TOKEN``, so a synthetic
    ``credentials.TELEGRAM_BOT_TOKEN`` change must restart it; Slack declares
    its tokens but ``start=None``, so it is never in the restart loop.
    """
    tele = next(d for d in builtin_channel_descriptors() if d.channel_type == "telegram")
    slack = next(d for d in builtin_channel_descriptors() if d.channel_type == "slack")
    return (slack, tele)


class TestChangedCredentialKeys:
    def test_matches_only_this_channels_declared_credentials(self):
        tele = next(d for d in builtin_channel_descriptors() if d.channel_type == "telegram")
        assert registry.changed_credential_keys(
            tele, {"credentials.TELEGRAM_BOT_TOKEN"}
        ) == frozenset({"TELEGRAM_BOT_TOKEN"})
        # A credential that belongs to another channel does not match.
        assert registry.changed_credential_keys(tele, {"credentials.DISCORD_BOT_TOKEN"}) == (
            frozenset()
        )
        # A config path is not a credential path.
        assert registry.changed_credential_keys(tele, {"telegram.bot_token"}) == frozenset()

    def test_a_channel_with_no_credentials_never_matches(self):
        wa = next(d for d in builtin_channel_descriptors() if d.channel_type == "whatsapp")
        assert registry.changed_credential_keys(wa, {"credentials.TELEGRAM_BOT_TOKEN"}) == (
            frozenset()
        )

    def test_teams_tenant_is_restart_relevant_but_not_a_readiness_credential(self):
        """A tenant-only .env edit (MICROSOFT_APP_TENANT_ID) must restart Teams:
        a live client authenticates against a fixed tenant and cannot adopt a
        corrected one. The tenant is declared in ``restart_credentials`` (which
        the matcher unions in), NOT ``credentials`` -- leaving it out of
        ``credentials`` keeps an unset tenant from reading as a missing
        credential, since an unset tenant is the supported multi-tenant mode."""
        teams = next(d for d in builtin_channel_descriptors() if d.channel_type == "teams")
        assert registry.changed_credential_keys(
            teams, {"credentials.MICROSOFT_APP_TENANT_ID"}
        ) == frozenset({"MICROSOFT_APP_TENANT_ID"})
        # The required app id/password still match too.
        assert registry.changed_credential_keys(
            teams, {"credentials.MICROSOFT_APP_ID"}
        ) == frozenset({"MICROSOFT_APP_ID"})
        # The tenant is deliberately NOT a readiness credential.
        assert "MICROSOFT_APP_TENANT_ID" not in teams.credentials
        assert "MICROSOFT_APP_TENANT_ID" in teams.restart_credentials

    def test_matching_is_case_insensitive_on_windows(self, monkeypatch):
        """On Windows os.environ is case-insensitive, so a .env credential key
        whose case differs from the declared constant still addresses the same
        token; the matcher must canonicalize both sides or a rotation dispatched
        under the other case would restart nothing. The returned key stays the
        declared constant. (Fixes the GPT Windows credential-match finding.)"""
        from kiro_crew import platform_compat

        tele = next(d for d in builtin_channel_descriptors() if d.channel_type == "telegram")
        # POSIX (case-sensitive): a lowercase path does NOT match.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False, raising=False)
        assert (
            registry.changed_credential_keys(tele, {"credentials.telegram_bot_token"})
            == frozenset()
        )
        # Windows (case-insensitive): it matches, returning the declared constant.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True, raising=False)
        assert registry.changed_credential_keys(
            tele, {"credentials.telegram_bot_token"}
        ) == frozenset({"TELEGRAM_BOT_TOKEN"})


class TestTeamsCloseClearsWebhookHandler:
    def test_closing_teams_clears_the_late_bound_webhook_handler(self):
        """Teams' inbound webhook route is pre-registered and outlives the client,
        dispatching to the late-bound state.teams_on_activity. Closing the Teams
        client (e.g. on a credential removal) must clear that handler, or the
        route would keep running turns for a closed client. The route handler
        already 503s when the handler is None. (Fixes the GPT Teams-after-removal
        finding.)"""
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        orch.dashboard_state = SimpleNamespace(
            channel_transports={}, teams_on_activity=lambda request: None
        )
        orch._channel_handles["teams"] = FakeClient(FakeTransport([]))

        async def run():
            async with orch._channel_restart_lock:
                await orch._close_channel_locked("teams")

        asyncio.run(run())
        assert (
            orch.dashboard_state.teams_on_activity is None
        ), "the late-bound Teams webhook handler must be cleared on close"

    def test_closing_a_non_teams_channel_leaves_the_teams_handler_alone(self):
        """Only closing Teams clears teams_on_activity; a sibling channel's close
        must not touch it."""
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        sentinel = lambda request: None  # noqa: E731
        orch.dashboard_state = SimpleNamespace(channel_transports={}, teams_on_activity=sentinel)
        orch._channel_handles["discord"] = FakeClient(FakeTransport([]))

        async def run():
            async with orch._channel_restart_lock:
                await orch._close_channel_locked("discord")

        asyncio.run(run())
        assert orch.dashboard_state.teams_on_activity is sentinel


#: What a reconnect reads for an enabled, credentialed Teams (dummy values).
_TEAMS_CREDS = {"MICROSOFT_APP_ID": "app-id", "MICROSOFT_APP_PASSWORD": "app-secret"}


class _TeamsLikeClient(FakeClient):
    """A started Teams client: the webhook handler the host may publish."""

    def on_activity(self, request):  # pragma: no cover - identity only
        return None


@pytest.fixture
def teams_restartable(monkeypatch):
    """A bootable 'teams' descriptor whose factory never binds the webhook itself."""
    started: list[_TeamsLikeClient] = []

    async def start(orch):
        client = _TeamsLikeClient(FakeTransport([]))
        started.append(client)
        return client

    desc = registry.ChannelDescriptor(
        channel_type="teams", start=start, boot_keys=frozenset({"enabled"})
    )
    monkeypatch.setattr(gw, "builtin_channel_descriptors", lambda: (desc,))
    monkeypatch.setattr(gw, "_channel_transport_permitted", lambda member: True)
    monkeypatch.setattr(GatewayOrchestrator, "_badge_unready_channels", lambda self, descs: None)
    return started


class TestTeamsWebhookPublishedOnlyForTheAcceptedClient:
    def _orch(self) -> GatewayOrchestrator:
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        orch._cfg = replace(orch._cfg, teams=replace(orch._cfg.teams, enabled=True))
        orch.dashboard_state = SimpleNamespace(channel_transports={}, teams_on_activity=None)
        return orch

    def test_a_start_superseded_mid_connect_never_binds_its_handler(self, teams_restartable):
        """A second credential edit closes Teams while a reconnect is still
        connecting. The superseded client is discarded, and because the handler
        is bound only once a client is the accepted handle, a webhook arriving in
        that window has nothing to reach but the route's 503. (Fixes the GPT
        connecting-Teams-client finding.)"""
        orch = self._orch()
        cfg = _cfg_with("teams", enabled=True)

        async def run():
            real_start = registry.start_channels

            async def start_then_supersede(*a, **k):
                handles = await real_start(*a, **k)
                # The window the finding names: the client exists, the connect
                # has not been accepted, and a credential removal closes Teams.
                assert orch.dashboard_state.teams_on_activity is None
                async with orch._channel_restart_lock:
                    await orch._close_channel_locked("teams")
                return handles

            with (
                patch.object(registry, "start_channels", start_then_supersede),
                patch.object(cfg, "load_credentials", return_value=_TEAMS_CREDS),
            ):
                result = await finished(
                    orch.restart_channel("teams", cfg=cfg), "restart_channel", timeout=5.0
                )
            assert result is None
            assert "teams" not in orch._channel_handles
            assert teams_restartable and teams_restartable[-1].closed is True

        asyncio.run(run())
        assert orch.dashboard_state.teams_on_activity is None

    def test_an_accepted_start_binds_its_handler(self, teams_restartable):
        """Control: an unsuperseded restart publishes the new client's handler."""
        orch = self._orch()
        cfg = _cfg_with("teams", enabled=True)
        with patch.object(cfg, "load_credentials", return_value=_TEAMS_CREDS):
            client = asyncio.run(orch.restart_channel("teams", cfg=cfg))
        assert client is not None and orch._channel_handles["teams"] is client
        assert orch.dashboard_state.teams_on_activity == client.on_activity

    def test_publishing_without_a_teams_handle_binds_nothing(self):
        orch = _make_orchestrator()
        orch.dashboard_state = SimpleNamespace(channel_transports={}, teams_on_activity=None)
        orch._publish_teams_webhook({"discord": FakeClient(FakeTransport([]))})
        assert orch.dashboard_state.teams_on_activity is None


class TestCredentialChangeRestartsChannel:
    def _orch_with_recorder(self, monkeypatch):
        monkeypatch.setattr(gw, "builtin_channel_descriptors", _cred_descriptors)
        orch = _make_orchestrator()
        orch._channel_transports_started = True
        calls: list[tuple[str, object]] = []

        async def fake_restart(channel_type, *, cfg=None):
            calls.append((channel_type, cfg))
            return None

        orch.restart_channel = fake_restart  # type: ignore[method-assign]
        return orch, calls

    def test_a_credential_change_restarts_the_owning_channel(self, monkeypatch):
        orch, calls = self._orch_with_recorder(monkeypatch)
        cfg = KiroCrewConfig()
        asyncio.run(_apply(orch, _change(cfg, "credentials.TELEGRAM_BOT_TOKEN")))
        assert [c[0] for c in calls] == ["telegram"]
        # Rebuilt from the watcher snapshot, which re-reads load_credentials.
        assert calls[0][1] is None

    def test_an_unrelated_credential_restarts_nothing(self, monkeypatch):
        orch, calls = self._orch_with_recorder(monkeypatch)
        cfg = KiroCrewConfig()
        # No bootable channel in this fixture declares KIRO_API_KEY.
        asyncio.run(_apply(orch, _change(cfg, "credentials.KIRO_API_KEY")))
        assert calls == []

    def test_slack_credentials_do_not_enter_the_restart_loop(self, monkeypatch):
        """Slack is host-managed (start=None): a Slack token change must not try to
        restart Slack through the bootable loop (it has no restart path)."""
        orch, calls = self._orch_with_recorder(monkeypatch)
        cfg = KiroCrewConfig()
        asyncio.run(_apply(orch, _change(cfg, "credentials.SLACK_BOT_TOKEN")))
        assert calls == []

    def test_a_credential_change_for_a_degraded_channel_is_deferred_not_dropped(self, monkeypatch):
        """A .env rotation for a channel whose config section is degraded must be
        DEFERRED (retried once the section validates), not restarted now and not
        silently dropped: the credential path lives in its own namespace, not
        under the section, so the degraded branch must defer it explicitly or the
        transport keeps the old token until a full restart. (Fixes the Opus
        degraded-credential finding.)"""
        from dataclasses import replace

        orch, calls = self._orch_with_recorder(monkeypatch)
        degraded = replace(KiroCrewConfig(), _degraded_sections=frozenset({"telegram"}))
        with pytest.raises(live.ConfigDeferred) as deferred:
            asyncio.run(_apply(orch, _change(degraded, "credentials.TELEGRAM_BOT_TOKEN")))
        assert calls == [], "a degraded channel is not restarted"
        assert (
            "credentials.TELEGRAM_BOT_TOKEN" in deferred.value.paths
        ), "the credential path is deferred for retry, not dropped"


class TestSlackCommandIsLive:
    """``slack.command`` needs no restart: the router answers every manifest
    name, and the applier refreshes the name help text and the Home tab show."""

    def test_the_settings_page_promises_no_restart(self):
        assert channel_restart_required("slack", ["command"]) is False

    def test_the_applier_refreshes_the_command_without_a_restart_notice(self, caplog):
        import logging

        orch = _make_orchestrator()
        orch.slack_command = "kirocrew"
        cfg = KiroCrewConfig()
        cfg.slack.command = "kirocrew-alice"
        with caplog.at_level(logging.WARNING):
            asyncio.run(orch._on_slack_config_change(_change(cfg, "slack.command")))
        assert orch.slack_command == "kirocrew-alice"
        assert not [r for r in caplog.records if "slack.command" in r.getMessage()]


class TestSlackCredentialChangeWarns:
    def test_a_slack_token_change_logs_a_restart_needed_notice(self, caplog):
        """Slack's socket is host-managed, so a .env token change cannot be applied
        live; the applier tells the operator a restart is needed (the honest
        fallback)."""
        import logging

        orch = _make_orchestrator()
        cfg = KiroCrewConfig()
        with caplog.at_level(logging.WARNING):
            asyncio.run(orch._on_slack_config_change(_change(cfg, "credentials.SLACK_BOT_TOKEN")))
        assert any(
            "Slack credential" in r.message and "restart" in r.message for r in caplog.records
        )
        # No token VALUE is ever logged, only the key name.
        assert "SLACK_BOT_TOKEN" in caplog.text

    def test_a_non_slack_credential_change_is_silent_in_the_slack_applier(self, caplog):
        import logging

        orch = _make_orchestrator()
        cfg = KiroCrewConfig()
        with caplog.at_level(logging.WARNING):
            asyncio.run(
                orch._on_slack_config_change(_change(cfg, "credentials.TELEGRAM_BOT_TOKEN"))
            )
        assert not any("Slack credential" in r.message for r in caplog.records)

    def test_a_lowercase_slack_key_on_windows_still_logs_the_notice(self, monkeypatch, caplog):
        """On Windows os.environ is case-insensitive, so a lowercase .env line
        rotates the same entry Slack authenticates with. The match must
        canonicalize like registry.changed_credential_keys, and the notice names
        the declared constant. On POSIX a lowercase name is a different variable
        and stays silent. (Fixes the GPT lowercase-Slack-rotation finding.)"""
        import logging

        from kiro_crew import platform_compat

        orch = _make_orchestrator()
        cfg = KiroCrewConfig()

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False, raising=False)
        with caplog.at_level(logging.WARNING):
            asyncio.run(orch._on_slack_config_change(_change(cfg, "credentials.slack_bot_token")))
        assert not any("Slack credential" in r.message for r in caplog.records)

        caplog.clear()
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True, raising=False)
        with caplog.at_level(logging.WARNING):
            asyncio.run(orch._on_slack_config_change(_change(cfg, "credentials.slack_bot_token")))
        notices = [r.getMessage() for r in caplog.records if "Slack credential" in r.message]
        assert len(notices) == 1 and "SLACK_BOT_TOKEN" in notices[0]

    def test_an_owner_change_logs_the_restart_needed_notice(self, caplog):
        """The owner id is read once at construction into ``_owner_id`` and the
        owner allowlist, so a replaced or removed owner in .env keeps the previous
        owner authorized until the next start. The applier names the owner key in
        the restart-needed notice, the same as a token edit."""
        import logging

        from kiro_crew.config.loader_credentials import CRED_OWNER_ID

        orch = _make_orchestrator()
        cfg = KiroCrewConfig()
        with caplog.at_level(logging.WARNING):
            asyncio.run(orch._on_slack_config_change(_change(cfg, f"credentials.{CRED_OWNER_ID}")))
        notices = [r.getMessage() for r in caplog.records if "Slack credential" in r.message]
        assert len(notices) == 1
        assert CRED_OWNER_ID in notices[0] and "owner" in notices[0]
        assert "restart" in notices[0]
