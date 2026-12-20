"""Further coverage for ``kiro_crew.slack.gateway``.

``test_slack_gateway.py``, ``test_slack_gateway_coverage.py`` and
``test_slack_gateway_cron_exec_coverage.py`` already drive the cron executor,
the autonudge fire paths and the happy arms of ``_deliver_result``. The
surfaces exercised here had no test anywhere in the suite before this file:

* ``_warn_if_kiro_cli_outdated`` — every arm: unspawnable binary, probe
  timeout (kill + bounded reap), cancellation, transport error, the
  outdated-version warning and the unparseable-output silence.
* ``_deliver_result`` — the ``slack`` / ``slack:<chan>`` / no-``dashboard_state``
  arms, the post-failure ``except``, and the ``default_deliver`` lookup failure.
* ``_connect_slack``'s reason extraction when the Slack error object's
  ``response`` cannot be read.
* ``_shutdown``'s slot-save failure arm and the three background-task
  cancellations (model download, auto-migration, boot update check).
* ``_init_dashboard`` / ``_init_api_server`` ``--port`` override + the
  ephemeral (``--port auto``) bound-port read-back.
* ``_start_embeddings``' custom-model arm, ``_auto_migrate_memory``'s
  reconcile-first / audit-failure / download-error arms and
  ``_set_memory_migrated``.
* ``_init_mcp_discovery``'s populated arm,
  ``_subagent_coalescer``'s broadcast closures, ``_notify_nudge_expired``'s
  runtime-budget wording, ``_persist_slot_title``'s no-log guard,
  ``_remember_options``' best-effort ``except``, ``_deliver_cron_response``'s
  unresolvable-channel and OPTIONS-post-failure arms, and
  ``_is_heartbeat_safe_tool``'s malformed-``mcp__``-prefix normalisation.

Everything is driven through mocked collaborators: ``asyncio``'s process
spawner, the process-tree killer, the embedding backend, the dashboard/API
server starters and the Slack client are all patched, so no subprocess, no
signal, no socket and no write outside the per-test ``KIROCREW_HOME`` (pinned
by ``test/conftest.py``) happens. Style and patch seams mirror
``test_slack_gateway.py``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from real_dashboard_state import _settle_real_dashboard_states  # noqa: F401
from real_dashboard_state import notes, real_dashboard_state

from kiro_crew.acp.types import AcpEvent
from kiro_crew.autonudge import (
    APPROVAL_STALL_REASON,
    CONSECUTIVE_FAILURE_REASON,
    MODEL_REFUSED_REASON,
    NudgeLoop,
)
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.chat_utils_slack_options import options_records
from kiro_crew.monitoring.models import (
    DEFAULT_MONITOR_CADENCE_SECS,
    DEFAULT_MONITOR_STALL_MIN_SECS,
    DEFAULT_MONITOR_STALL_TICKS,
    MonitorObservation,
    MonitorObservationStatus,
    MonitorOutcome,
    MonitorState,
)
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until, finished

# ─── Helpers ─────────────────────────────────────────────────────────────

#: A GitHub token with a valid checksum, retained as a monitor target.
_NOTICE_TOKEN = github_classic(seed=167)
#: The English dashboard copy a gateway note names (``i18n``) must say what the note stores.
_EN_CATALOG = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"


def _make_orchestrator(**kwargs: Any) -> Any:
    """Build a GatewayOrchestrator with mocked credentials (no Slack tokens).

    Returned as ``Any`` on purpose: every test below swaps real collaborators
    for mocks, which do not satisfy the declared attribute types.
    """
    cfg = KiroCrewConfig()
    creds = {"KIROCREW_OWNER_ID": "U_OWNER"}
    with patch.object(cfg, "load_credentials", return_value=creds):
        return gw.GatewayOrchestrator(
            cfg,
            no_dashboard=kwargs.pop("no_dashboard", True),
            no_crons=kwargs.pop("no_crons", True),
            no_open=True,
        )


def _mock_dashboard_state() -> MagicMock:
    ds = MagicMock()
    ds._slots = {}
    ds.notify = MagicMock()
    ds.push_slots_update = MagicMock()
    ds.push_refresh = MagicMock()
    ds.push_slot_title = MagicMock()
    ds.broadcast_ws = MagicMock()
    ds.broadcast_ws_subagent_subscribers = MagicMock()
    ds.get_slot = MagicMock(return_value=None)
    ds.channel_transports = {}
    return ds


def _monitor_notice(ds: MagicMock) -> tuple[str, str, dict | None, str | None]:
    """``(title, body, meta, priority)`` of the one monitor notice *ds* received.

    A merged pull request is pushed on the bus as a passive payload; every other
    notice goes through ``notify`` at the channel's priority (``None`` here).
    """
    pushes = ds.notification_bus.push.call_args_list
    notifies = ds.notify.call_args_list
    assert len(pushes) + len(notifies) == 1, (pushes, notifies)
    if pushes:
        payload = pushes[0].args[0]
        return payload.title, payload.body, payload.meta or None, payload.priority
    call = notifies[0]
    return call.args[1], call.args[2], call.kwargs["meta"], None


def _mock_slack(*, dm: str | None = "D1") -> MagicMock:
    slack = MagicMock()
    slack.open_dm = AsyncMock(return_value=dm)
    slack.post_message = AsyncMock(return_value="111.1")
    slack.post_blocks = AsyncMock(return_value="222.2")
    return slack


def _slack_default_deliver() -> Any:
    """Pin ``heartbeat.default_deliver`` to "slack" for tagless deliveries."""
    return patch.object(
        gw.KiroCrewConfig,
        "load",
        return_value=SimpleNamespace(heartbeat=SimpleNamespace(default_deliver="slack")),
    )


# ═══════════════════════════════════════════════════════════════════════════
# Tests: _is_heartbeat_safe_tool normalisation
# ═══════════════════════════════════════════════════════════════════════════


class TestHeartbeatSafeToolNormalisation:
    """The title is never parsed: a malformed or a well-formed ``mcp__`` / ``@server``
    title with no trusted identity behind it is refused the same way."""

    @pytest.mark.parametrize(
        "title", ["mcp__foo", "@server-only", "mcp__kirocrew-core__learn_list", ""]
    )
    def test_a_title_alone_is_refused(self, title: str):
        event = AcpEvent(kind="permission_request", title=title, tool_kind="mcp")
        assert event.mcp_identity_trusted is False
        assert gw._is_heartbeat_safe_tool(event) is False


# ═══════════════════════════════════════════════════════════════════════════
# Tests: _warn_if_kiro_cli_outdated
# ═══════════════════════════════════════════════════════════════════════════


def _probe_proc(communicate: Any, *, returncode: int = 0) -> MagicMock:
    proc = MagicMock()
    proc.pid = 424242
    proc.returncode = returncode
    proc.communicate = communicate
    proc.kill = MagicMock()
    return proc


class TestWarnIfKiroCliOutdated:
    """The boot-time kiro-cli version probe never raises and never hangs."""

    @pytest.fixture(autouse=True)
    def _resolvable_kiro_cli(self):
        """Every arm below exercises the spawn, which now needs a resolved path.

        The probe resolves kiro-cli from the fixed install directories before
        spawning, so without this the arms would take the "not installed" early
        return on a host that has no kiro-cli and assert against a spawn that
        never happened. The refusal path itself is covered separately by
        :meth:`test_unresolvable_binary_never_spawns`.
        """
        with patch("kiro_crew.kiro_cli.resolve_kiro_cli", return_value="/opt/pinned/bin/kiro-cli"):
            yield

    @pytest.mark.asyncio
    async def test_unresolvable_binary_never_spawns(self, capsys):
        """An unresolvable kiro-cli is not spawned by bare name.

        This probe runs unattended at gateway boot, so falling back to a bare
        argv0 would let a `PATH`-planted shim execute here — the `--version`
        argument is no protection. Nothing to warn about, so nothing runs.
        """
        orch = _make_orchestrator()
        with patch("kiro_crew.kiro_cli.resolve_kiro_cli", return_value=None):
            with patch("asyncio.create_subprocess_exec") as spawn:
                await orch._warn_if_kiro_cli_outdated()
        spawn.assert_not_called()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_the_kas_bundle_route_skips_the_probe(self, capsys):
        """KAS selected and ``agent.kas_bundle`` on: the engine is Crew's own
        install, so the resolved kiro-cli -- the fixture resolves one -- decides
        nothing about this gateway's sessions and is neither pinned nor spawned.
        The predicate is the shared ``agent_sdk.kas_bundle.kas_bundle_route``,
        read through ``KiroCrewConfig.load``."""
        orch = _make_orchestrator()
        base = KiroCrewConfig()
        cfg = replace(base, agent=replace(base.agent, acp_backend="kas", kas_bundle=True))
        with patch.object(KiroCrewConfig, "load", classmethod(lambda cls: cfg)):
            with patch.object(gw, "_pinned_kiro_cli", AsyncMock()) as pinned:
                with patch("asyncio.create_subprocess_exec") as spawn:
                    await orch._warn_if_kiro_cli_outdated()
        pinned.assert_not_awaited()
        spawn.assert_not_called()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_probe_execs_resolved_absolute_path(self):
        """The resolved absolute path is argv0, and `PATH` is out of the lookup."""

        async def _communicate() -> tuple[bytes, bytes]:
            return (b"kiro-cli 9.9.9", b"")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        with patch(
            "kiro_crew.kiro_cli.resolve_kiro_cli", return_value="/opt/pinned/bin/kiro-cli"
        ) as mock_resolve:
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)) as spawn:
                await orch._warn_if_kiro_cli_outdated()
        assert spawn.await_args.args[0] == "/opt/pinned/bin/kiro-cli"
        mock_resolve.assert_called_once_with(include_inherited_path=False)

    @pytest.mark.asyncio
    async def test_path_only_install_is_refused_but_reported(self, caplog):
        """A PATH-only install is refused for the spawn AND named in the log.

        Refusing is the point of the pin, but silence about it would leave a
        host that never auto-updates and never warns it is outdated with nothing
        in `gateway.log` to say why. The line has to name the override, which is
        the operator's way out.
        """
        orch = _make_orchestrator()

        def _resolve(**kwargs: Any) -> str | None:
            # Pinned lookup misses; the unpinned one (PATH included) hits.
            return None if kwargs.get("include_inherited_path") is False else "/w/venv/bin/kiro-cli"

        with caplog.at_level("WARNING"):
            with patch("kiro_crew.kiro_cli.resolve_kiro_cli", side_effect=_resolve):
                with patch("asyncio.create_subprocess_exec") as spawn:
                    await orch._warn_if_kiro_cli_outdated()
        spawn.assert_not_called()
        assert "KIROCREW_KIRO_BIN" in caplog.text

    @pytest.mark.asyncio
    async def test_absent_backend_is_refused_quietly(self, caplog):
        """No kiro-cli anywhere is not a problem to report — the backend is optional."""
        orch = _make_orchestrator()
        with caplog.at_level("WARNING"):
            with patch("kiro_crew.kiro_cli.resolve_kiro_cli", return_value=None):
                with patch("asyncio.create_subprocess_exec") as spawn:
                    await orch._warn_if_kiro_cli_outdated()
        spawn.assert_not_called()
        assert "KIROCREW_KIRO_BIN" not in caplog.text

    @pytest.mark.asyncio
    async def test_slow_home_directory_cannot_stall_boot(self, caplog):
        """A wedged path lookup is bounded, and the refusal keeps boot moving.

        `_init_services` awaits this probe BEFORE `_init_dashboard` binds its
        socket, so an unbounded lookup on an unresponsive network-mounted home
        would mean the dashboard never comes up at all.
        """
        orch = _make_orchestrator()
        release = threading.Event()

        def _hang(**kwargs: Any) -> str:
            # Held until the asserts are done, so it outlives the budget pinned below.
            # The loop's teardown joins this worker thread, so it must not outlive the test.
            release.wait(30)
            return "/opt/pinned/bin/kiro-cli"

        try:
            with caplog.at_level("WARNING"):
                with patch.object(gw, "_KIRO_CLI_RESOLVE_TIMEOUT_SECS", 0.01):
                    with patch("kiro_crew.kiro_cli.resolve_kiro_cli", side_effect=_hang):
                        with patch("asyncio.create_subprocess_exec") as spawn:
                            await orch._warn_if_kiro_cli_outdated()
            spawn.assert_not_called()
            assert "exceeded" in caplog.text
        finally:
            release.set()

    @pytest.mark.asyncio
    async def test_unspawnable_binary_is_silent(self, capsys):
        orch = _make_orchestrator()
        with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError("kiro-cli")):
            await orch._warn_if_kiro_cli_outdated()
        assert "outdated" not in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_probe_timeout_kills_and_reaps(self, caplog):
        calls: list[int] = []

        async def _communicate() -> tuple[bytes, bytes]:
            calls.append(1)
            if len(calls) == 1:
                await asyncio.sleep(0.05)  # outlives the 1ms budget below
            return (b"kiro-cli 9.9.9", b"")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        orch._KIRO_CLI_VERSION_TIMEOUT_SECS = 0.001
        with caplog.at_level("WARNING"):
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
                with patch.object(
                    gw.platform_compat, "kill_process_tree_async", AsyncMock()
                ) as killer:
                    await orch._warn_if_kiro_cli_outdated()
        killer.assert_awaited_once()
        assert killer.await_args.args[0] == 424242
        # The reap re-entered communicate() rather than leaving a zombie.
        assert len(calls) == 2
        assert "timed out" in caplog.text

    @pytest.mark.asyncio
    async def test_cancellation_kills_child_and_propagates(self):
        async def _communicate() -> tuple[bytes, bytes]:
            raise asyncio.CancelledError

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(gw.platform_compat, "kill_process_tree_async", AsyncMock()) as killer:
                with pytest.raises(asyncio.CancelledError):
                    await orch._warn_if_kiro_cli_outdated()
        killer.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_transport_error_falls_back_to_plain_kill(self):
        async def _communicate() -> tuple[bytes, bytes]:
            raise BrokenPipeError("pipe gone")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        # Tree kill refused (already-dead child) -> plain proc.kill() fallback.
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            with patch.object(
                gw.platform_compat,
                "kill_process_tree_async",
                AsyncMock(side_effect=ProcessLookupError),
            ):
                await orch._warn_if_kiro_cli_outdated()  # must not raise
        proc.kill.assert_called_once()

    @pytest.mark.asyncio
    async def test_outdated_version_warns(self, capsys):
        async def _communicate() -> tuple[bytes, bytes]:
            return (b"kiro-cli 1.25.0\n", b"")

        proc = _probe_proc(_communicate)
        orch = _make_orchestrator()
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
            await orch._warn_if_kiro_cli_outdated()
        out = capsys.readouterr().out
        assert "1.25 is outdated" in out

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "output",
        [
            pytest.param(b"kiro-cli 1.26.0\n", id="test_current_version_is_quiet"),
            pytest.param(b"some-other-binary\n", id="test_unparseable_output_is_silent"),
        ],
    )
    async def test_probe_output_without_a_warning(self, capsys, output: bytes):
        async def _communicate() -> tuple[bytes, bytes]:
            return (output, b"")

        orch = _make_orchestrator()
        spawn = AsyncMock(return_value=_probe_proc(_communicate))
        with patch("asyncio.create_subprocess_exec", spawn):
            await orch._warn_if_kiro_cli_outdated()
        spawn.assert_awaited_once()
        assert "outdated" not in capsys.readouterr().out


# ═══════════════════════════════════════════════════════════════════════════
# Tests: _deliver_result routing arms
# ═══════════════════════════════════════════════════════════════════════════


class TestDeliverResultRouting:
    """Background-result routing for the Slack and no-dashboard arms."""

    @pytest.mark.asyncio
    async def test_default_deliver_lookup_failure_falls_through(self, tmp_path):
        orch = _make_orchestrator()
        orch.slack = None
        ds = real_dashboard_state(tmp_path)
        orch.dashboard_state = ds
        with patch.object(gw.KiroCrewConfig, "load", side_effect=RuntimeError("no config")) as load:
            await orch._deliver_result("Title", "task", "result", "")
            # A Slack-less, dashboard-less host takes the same arm and delivers nowhere.
            orch.dashboard_state = None
            await orch._deliver_result("Title", "task", "result", "")
        assert load.call_count == 2
        # The failed lookup keeps the tagless default arm: a bell, no new slot.
        assert notes(ds) == [("heartbeat", "Title", "task\n\nresult")]
        assert list(ds._slots) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "deliver",
        [
            pytest.param("dashboard:s1", id="test_dashboard_slot_arm_without_dashboard_state"),
            pytest.param("dashboard", id="test_new_slot_arm_without_dashboard_state"),
        ],
    )
    async def test_dashboard_arm_without_dashboard_state(self, deliver: str):
        orch = _make_orchestrator()
        orch.dashboard_state = None
        orch.slack = _mock_slack()
        await orch._deliver_result("Title", "task", "result", deliver)
        # The dashboard arm returns early; the default Slack-DM arm never runs.
        orch.slack.open_dm.assert_not_awaited()
        orch.slack.post_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_slack_only_arm_posts_dm_without_notifying(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        orch.slack = _mock_slack(dm="D9")
        await orch._deliver_result("Title", "task", "result", "slack")
        orch.slack.open_dm.assert_awaited_once_with("U_OWNER")
        assert orch.slack.post_message.await_count >= 1
        assert orch.slack.post_message.await_args.args[0] == "D9"
        # "slack" is Slack-ONLY: no bell notification.
        ds.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_slack_only_arm_survives_dm_failure(self):
        orch = _make_orchestrator()
        orch.dashboard_state = None
        orch.slack = _mock_slack()
        orch.slack.open_dm = AsyncMock(side_effect=RuntimeError("slack down"))
        await orch._deliver_result("Title", "task", "result", "slack")
        orch.slack.open_dm.assert_awaited_once_with("U_OWNER")
        orch.slack.post_message.assert_not_awaited()

    @pytest.mark.parametrize("connected", [True, False])
    @pytest.mark.asyncio
    async def test_slack_only_arm_waits_out_a_reconnect(self, connected: bool):
        # A report finishing while a Reconnect has cleared the client posts with
        # the client the attempt publishes; when the attempt fails, the
        # Slack-only arm keeps the report as a notification instead of dropping it.
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        orch.slack = None
        new_client = _mock_slack(dm="D9")

        async def _attempt() -> dict:
            orch._slack_reconnecting = False
            if connected:
                orch.slack = new_client
            else:
                orch._slack_client_lost = True
            return {"connected": connected}

        orch._slack_reconnecting = True
        orch._slack_reconnect_task = asyncio.create_task(_attempt())
        await orch._deliver_result("Title", "task", "result", "slack")
        if connected:
            new_client.open_dm.assert_awaited_once_with("U_OWNER")
            assert new_client.post_message.await_args.args[0] == "D9"
            ds.notify.assert_not_called()
        else:
            new_client.open_dm.assert_not_awaited()
            ds.notify.assert_called_once_with(
                "heartbeat", "Title", "task\n\nresult", i18n={"id": "heartbeat_result"}
            )

    @pytest.mark.asyncio
    async def test_slack_channel_arm_without_ts_posts_to_the_channel(self, monkeypatch):
        # "slack:C1" names a channel and no thread: post there as a new message
        # (no owner-DM fallback), and still ring the bell. The tag is
        # agent-writable, so the channel must be tracked for the post to happen —
        # see test_slack_heartbeat_channel_deliver.py for the refusal legs.
        monkeypatch.setattr("kiro_crew.slack.gateway.is_tracked_channel", lambda c: c == "C1")
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        orch.slack = _mock_slack(dm="D7")
        await orch._deliver_result("Title", "task", "result", "slack:C1")
        orch.slack.open_dm.assert_not_awaited()
        assert orch.slack.post_message.await_args.args[0] == "C1"
        assert orch.slack.post_message.await_args.args[2] is None
        ds.notify.assert_called_once()
        assert ds.notify.call_args.args[0] == "heartbeat"
        assert ds.notify.call_args.kwargs == {"i18n": {"id": "heartbeat_result"}}

    @pytest.mark.asyncio
    async def test_slack_channel_arm_with_empty_channel_falls_back_to_dm(self, tmp_path):
        # A truncated tag ("slack:") has no channel to post to: posting to ""
        # would raise inside the swallowed except and lose the report, so the
        # owner-DM leg still covers it.
        orch = _make_orchestrator()
        ds = real_dashboard_state(tmp_path)
        orch.dashboard_state = ds
        orch.slack = _mock_slack(dm="D7")
        await orch._deliver_result("Title", "task", "result", "slack:")
        orch.slack.open_dm.assert_awaited_once_with("U_OWNER")
        assert orch.slack.post_message.await_args.args[0] == "D7"
        assert notes(ds) == [("heartbeat", "Title", "task\n\nresult")]

    @pytest.mark.asyncio
    async def test_default_arm_notifies_even_when_dm_unavailable(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        orch.slack = _mock_slack(dm=None)
        with _slack_default_deliver():
            await orch._deliver_result("Title", "task", "result", "")
        orch.slack.open_dm.assert_awaited_once_with("U_OWNER")
        orch.slack.post_message.assert_not_awaited()
        ds.notify.assert_called_once_with(
            "heartbeat", "Title", "task\n\nresult", i18n={"id": "heartbeat_result"}
        )

    @pytest.mark.asyncio
    async def test_default_arm_notifies_after_post_failure(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        orch.slack = _mock_slack()
        orch.slack.post_message = AsyncMock(side_effect=RuntimeError("rate limited"))
        with _slack_default_deliver():
            await orch._deliver_result("Title", "task", "result", "")
        # The Slack failure is swallowed; the bell still fires.
        orch.slack.post_message.assert_awaited_once()
        assert orch.slack.post_message.await_args.args[0] == "D1"
        ds.notify.assert_called_once_with(
            "heartbeat", "Title", "task\n\nresult", i18n={"id": "heartbeat_result"}
        )


# ═══════════════════════════════════════════════════════════════════════════
# Tests: _connect_slack
# ═══════════════════════════════════════════════════════════════════════════


class TestConnectSlack:
    """Connect failures stay non-fatal and record a short reason."""

    @pytest.mark.asyncio
    async def test_unreadable_error_response_falls_back_to_class_name(self):
        class _Boom(Exception):
            pass

        exc = _Boom("connect refused")
        resp = MagicMock()
        resp.get = MagicMock(side_effect=TypeError("not a mapping"))
        exc.response = resp  # type: ignore[attr-defined]

        orch = _make_orchestrator()
        orch._socket_client = MagicMock()
        orch._socket_client.connect = AsyncMock(side_effect=exc)
        with patch.object(gw, "_channel_transport_permitted", return_value=True):
            assert await orch._connect_slack() is False
        assert orch._slack_connect_error == "_Boom"

    @pytest.mark.asyncio
    async def test_socks_proxy_error_keeps_its_actionable_reason(self):
        from kiro_crew.slack.socket_mode_proxy import SocksProxyUnavailable

        exc = SocksProxyUnavailable("SOCKS proxy set but python-socks is not installed")
        orch = _make_orchestrator()
        orch._socket_client = MagicMock()
        orch._socket_client.connect = AsyncMock(side_effect=exc)
        with patch.object(gw, "_channel_transport_permitted", return_value=True):
            assert await orch._connect_slack() is False
        assert orch._slack_connect_error == "SOCKS proxy set but python-socks is not installed"

    @pytest.mark.asyncio
    async def test_governance_denial_drops_socket_client(self):
        orch = _make_orchestrator()
        orch._socket_client = MagicMock()
        orch._socket_client.connect = AsyncMock()
        with patch.object(gw, "_channel_transport_permitted", return_value=False):
            assert await orch._connect_slack() is False
        assert orch._socket_client is None


# ═══════════════════════════════════════════════════════════════════════════
# Tests: _shutdown
# ═══════════════════════════════════════════════════════════════════════════


class TestShutdownExtras:
    """Teardown arms not reached by ``test_slack_gateway.py``."""

    @pytest.mark.asyncio
    async def test_slot_save_failure_does_not_abort_shutdown(self):
        orch = _make_orchestrator()
        orch.cron_svc = None
        orch.heartbeat_svc = None
        orch.subagent_mgr = None
        orch.sessions = None
        orch._dashboard_runner = None
        ds = _mock_dashboard_state()
        ds._loop_watchdog = None
        ds._loop_heartbeat = None
        orch.dashboard_state = ds
        orch._stop_mcp_broker = AsyncMock()
        with patch(
            "kiro_crew.dashboard.chat.save_all_slots_to_history",
            side_effect=RuntimeError("history lock"),
        ):
            await orch._shutdown()
        # Teardown continued past the failed save.
        ds.file_indexes.stop_all.assert_called_once_with()
        orch._stop_mcp_broker.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_pending_eager_spawn_ends_inside_the_shutdown(self):
        """A slot's speculative start is cancelled and awaited by the shutdown.

        Left running, a start still debouncing wakes mid-teardown and spawns an
        agent no session teardown can reach, and the task outlives the gateway.
        """
        orch = _make_orchestrator()
        orch.cron_svc = None
        orch.heartbeat_svc = None
        orch.subagent_mgr = None
        orch.sessions = None
        orch._dashboard_runner = None
        orch._stop_mcp_broker = AsyncMock()
        ds = _mock_dashboard_state()
        ds._loop_watchdog = None
        ds._loop_heartbeat = None
        orch.dashboard_state = ds
        debouncing = asyncio.Event()

        async def _debouncing_start() -> None:
            debouncing.set()
            await asyncio.Event().wait()

        start = asyncio.create_task(_debouncing_start())
        ds._slots = {"s1": SimpleNamespace(_eager_spawn_task=start)}
        try:
            await await_until(debouncing, what="the eager start's debounce")
            with patch("kiro_crew.dashboard.chat.save_all_slots_to_history"):
                await await_until(asyncio.ensure_future(orch._shutdown()), what="the shutdown")
            assert start.cancelled()
        finally:
            start.cancel()
            await asyncio.gather(start, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_cancels_background_tasks_and_closes_socket(self):
        orch = _make_orchestrator()
        orch.cron_svc = None
        orch.heartbeat_svc = None
        orch.subagent_mgr = None
        orch.sessions = None
        orch.dashboard_state = None
        orch._dashboard_runner = None
        orch._stop_mcp_broker = AsyncMock()
        orch._socket_client = MagicMock()
        orch._socket_client.close = AsyncMock()

        async def _forever() -> None:
            await asyncio.sleep(30)

        model = asyncio.create_task(_forever())
        migrate = asyncio.create_task(_forever())
        update = asyncio.create_task(_forever())
        orch._model_download_task = model
        orch._auto_migrate_task = migrate
        orch._update_check_task = update
        with patch.object(gw.registry, "shutdown_tasks", return_value=[]):
            await orch._shutdown()
        orch._socket_client.close.assert_awaited_once()
        assert model.cancelled() and migrate.cancelled() and update.cancelled()

    @pytest.mark.asyncio
    async def test_the_update_task_finishes_stopping_before_the_teardown(self):
        """An installer's rollback finishes before services are torn down.

        The update task's own cancel arm stops the installer with SIGTERM and a
        grace. Shutdown cancels it first and waits for it before the teardown,
        or its 10 s cap can exit the process with the installer orphaned
        mid-write.
        """
        orch = _make_orchestrator()
        orch.cron_svc = None
        orch.heartbeat_svc = None
        orch.subagent_mgr = None
        orch.sessions = None
        orch.dashboard_state = None
        orch._dashboard_runner = None
        stopped: list[str] = []
        orch._stop_mcp_broker = AsyncMock(side_effect=lambda: stopped.append("teardown"))

        async def _installer_running() -> None:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)  # the installer's own rollback
                stopped.append("update")
                raise

        orch._update_check_task = asyncio.create_task(_installer_running())
        await asyncio.sleep(0)
        with patch.object(gw.registry, "shutdown_tasks", return_value=[]):
            await finished(orch._shutdown(), "orchestrator shutdown")

        assert stopped == ["update", "teardown"]

    @pytest.mark.asyncio
    async def test_an_update_task_that_will_not_stop_does_not_hold_shutdown(self, monkeypatch):
        orch = _make_orchestrator()
        orch.cron_svc = None
        orch.heartbeat_svc = None
        orch.subagent_mgr = None
        orch.sessions = None
        orch.dashboard_state = None
        orch._dashboard_runner = None
        orch._stop_mcp_broker = AsyncMock()
        monkeypatch.setattr(gw, "UPDATE_INSTALLER_STOP_SECS", 0.05)
        release = asyncio.Event()

        async def _wedged() -> None:
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

        update = asyncio.create_task(_wedged(), name="update-coordinator")
        orch._update_check_task = update
        await asyncio.sleep(0)
        try:
            with (
                patch.object(gw.registry, "shutdown_tasks", return_value=[]),
                patch.object(gw.logger, "warning") as warning,
            ):
                await finished(orch._shutdown(), "orchestrator shutdown")
            assert not update.done()
            # The warning names the task that would not stop, so a reader chasing
            # an orphaned install knows which installer it was.
            stuck = [call for call in warning.call_args_list if "did not stop" in str(call.args[0])]
            assert len(stuck) == 1
            assert stuck[0].args[0] % stuck[0].args[1:] == (
                "Update work did not stop within 0s (update-coordinator); continuing shutdown"
            )
        finally:
            release.set()
            await await_until(update, timeout=5, what="the released installer")


# ═══════════════════════════════════════════════════════════════════════════
# Tests: _init_dashboard / _init_api_server port handling
# ═══════════════════════════════════════════════════════════════════════════


def _prepared_orchestrator() -> Any:
    orch = _make_orchestrator()
    orch._cfg.dashboard.url = "http://127.0.0.1:5476"
    orch.sessions = MagicMock()
    orch.cron_svc = MagicMock()
    orch.subagent_mgr = None
    orch.task_runner = None
    orch.slack = None
    return orch


class TestDashboardPortSelection:
    """``--port`` override + ephemeral bound-port read-back."""

    @pytest.mark.asyncio
    async def test_ephemeral_port_is_read_back_from_runner(self):
        orch = _prepared_orchestrator()
        orch._port_override = "auto"
        runner = MagicMock()
        runner.addresses = [("127.0.0.1", 54321)]
        ds = _mock_dashboard_state()
        with patch.object(gw, "LessonStore", MagicMock()):
            with patch.object(gw, "start_dashboard", AsyncMock(return_value=(runner, ds))) as start:
                await orch._init_dashboard()
        assert start.await_args.kwargs["port"] == 0
        assert orch._dashboard_port == 54321
        assert ds.no_crons is True

    @pytest.mark.asyncio
    async def test_ephemeral_port_is_the_reserved_one_whatever_the_runner_lists_first(self):
        """Other listeners first on the runner: the port is still the gateway's own."""
        orch = _prepared_orchestrator()
        orch._port_override = "auto"
        runner = SimpleNamespace(
            app={"served_port": 54321},
            addresses=[("127.0.0.1", 8443), ("::1", 8443, 0, 0), ("127.0.0.1", 54321)],
        )
        ds = _mock_dashboard_state()
        with patch.object(gw, "LessonStore", MagicMock()):
            with patch.object(gw, "start_dashboard", AsyncMock(return_value=(runner, ds))):
                await orch._init_dashboard()
        assert orch._dashboard_port == 54321

    @pytest.mark.asyncio
    async def test_literal_port_override_is_used_verbatim(self):
        orch = _prepared_orchestrator()
        orch._port_override = "8123"
        runner = MagicMock()
        runner.addresses = [("127.0.0.1", 999)]
        with patch.object(gw, "LessonStore", MagicMock()):
            with patch.object(
                gw, "start_dashboard", AsyncMock(return_value=(runner, _mock_dashboard_state()))
            ) as start:
                await orch._init_dashboard()
        assert start.await_args.kwargs["port"] == 8123
        # A non-zero request means the runner's bound address is never consulted.
        assert orch._dashboard_port == 8123

    @pytest.mark.asyncio
    async def test_skill_set_aside_by_the_builtin_sync_is_announced(self, tmp_path):
        orch = _prepared_orchestrator()
        backup = tmp_path / ".widgets.user-backup"
        sync_done: asyncio.Future = asyncio.get_running_loop().create_future()
        orch._skills_sync_task = sync_done
        ds = _mock_dashboard_state()
        noted = asyncio.Event()
        ds.notify.side_effect = lambda *args, **kwargs: noted.set()
        with patch.object(gw, "LessonStore", MagicMock()):
            with patch.object(gw, "start_dashboard", AsyncMock(return_value=(MagicMock(), ds))):
                await orch._init_dashboard()
        # The sync can finish after the dashboard binds; the note waits for it.
        assert not ds.notify.called
        sync_done.set_result([("widgets", backup)])
        await await_until(noted, what="the set-aside note")
        kind, title, body = ds.notify.call_args.args
        assert kind == "skills"
        params = {"name": "widgets", "path": str(backup)}
        assert ds.notify.call_args.kwargs == {"i18n": {"id": "skill_set_aside", "params": params}}
        copy = json.loads(_EN_CATALOG.read_text(encoding="utf-8"))["components"]["notifications"]
        assert title == copy["systemNote"]["skill_set_aside_title"].replace("{{name}}", "widgets")
        assert body == (
            copy["systemNote"]["skill_set_aside_body"]
            .replace("{{name}}", "widgets")
            .replace("{{path}}", str(backup))
        )

    @pytest.mark.asyncio
    async def test_api_server_ephemeral_port_is_read_back(self):
        orch = _prepared_orchestrator()
        orch._port_override = "auto"
        runner = MagicMock()
        runner.addresses = [("127.0.0.1", 45454)]
        ds = _mock_dashboard_state()
        with patch.object(gw, "LessonStore", MagicMock()):
            with patch(
                "kiro_crew.dashboard.start_api_server", AsyncMock(return_value=(runner, ds))
            ) as start:
                await orch._init_api_server()
        assert start.await_args.kwargs["port"] == 0
        assert orch._dashboard_port == 45454
        assert ds.no_crons is True

    @pytest.mark.asyncio
    async def test_api_server_literal_port_override(self):
        orch = _prepared_orchestrator()
        orch._port_override = "9100"
        runner = MagicMock()
        runner.addresses = [("127.0.0.1", 1)]
        with patch.object(gw, "LessonStore", MagicMock()):
            with patch(
                "kiro_crew.dashboard.start_api_server",
                AsyncMock(return_value=(runner, _mock_dashboard_state())),
            ) as start:
                await orch._init_api_server()
        assert start.await_args.kwargs["port"] == 9100
        assert orch._dashboard_port == 9100


# ═══════════════════════════════════════════════════════════════════════════
# Tests: embeddings + auto-migration
# ═══════════════════════════════════════════════════════════════════════════


class TestStartEmbeddings:
    """A custom model that cannot be used is reported, not downloaded."""

    @pytest.mark.asyncio
    async def test_unusable_custom_model_warns_and_skips_bind(self, caplog):
        orch = _make_orchestrator()
        orch.vector_memory = MagicMock()
        orch.vector_memory.embed_fn = None
        # A stand-in for the download task: boot adds a done-callback to whatever it gets.
        sentinel = asyncio.get_running_loop().create_future()
        with caplog.at_level("WARNING"):
            with patch.object(gw, "model_file_present", return_value=False):
                with patch.object(gw, "embedding_model_is_custom", return_value=True):
                    with patch.object(gw, "start_background_model_download", return_value=sentinel):
                        await orch._start_embeddings()
        assert orch.vector_memory.embed_fn is None
        assert orch.vector_memory.embed_fn_factory is gw.make_sync_embed_fn
        assert orch._model_download_task is sentinel
        assert "Custom embedding model is not usable" in caplog.text


class TestAutoMigrateMemory:
    """Boot-time markdown→vector migration and the re-embed sweep."""

    @pytest.mark.asyncio
    async def test_migration_flips_flag_and_survives_audit_failure(self):
        orch = _make_orchestrator()
        store = MagicMock()
        store.embed_fn = None
        store.migrate_from_markdown = MagicMock(
            return_value={"semantic": 2, "episodic": 3, "skipped": 1}
        )
        store._log_event = MagicMock(side_effect=RuntimeError("audit sink down"))
        store.backfill_missing_embeddings = MagicMock(return_value=3)
        orch.vector_memory = store
        orch._cfg.memory.migrated = False
        orch.consolidator = MagicMock()
        orch._set_memory_migrated = AsyncMock()
        embedder = MagicMock()
        embedder.is_ready = MagicMock(return_value=True)
        embedder.wait_ready = MagicMock(return_value=True)

        with patch.object(gw, "get_shared_embedder", return_value=embedder):
            with patch.object(gw, "model_file_present", return_value=True):
                with patch.object(gw, "make_sync_embed_fn", return_value=lambda s: [0.0]):
                    with patch.object(gw, "reconcile_store_embedding_space") as reconcile:
                        with patch("kiro_crew.memory.legacy_memory_present", return_value=True):
                            await orch._auto_migrate_memory()

        orch._set_memory_migrated.assert_awaited_once_with(True)
        assert orch._cfg.memory.migrated is True
        assert orch.consolidator._migrated is True
        store.migrate_from_markdown.assert_called_once()
        store.backfill_missing_embeddings.assert_called_once()
        # Reconciled once up front (ready backend) and once inside the sweep.
        assert reconcile.call_count == 2

    @pytest.mark.asyncio
    @pytest.mark.xdist_group("caplog_slack_gw")
    async def test_download_error_and_unready_model_defer_the_sweep(self, caplog):
        orch = _make_orchestrator()
        store = MagicMock()
        store.embed_fn = None
        orch.vector_memory = store
        orch._cfg.memory.migrated = True  # phase 1 already done
        orch.consolidator = None
        embedder = MagicMock()
        embedder.is_ready = MagicMock(return_value=False)
        embedder.wait_ready = MagicMock(return_value=False)

        async def _boom() -> None:
            raise RuntimeError("download failed")

        orch._model_download_task = asyncio.create_task(_boom())

        with caplog.at_level("INFO"):
            with patch.object(gw, "get_shared_embedder", return_value=embedder):
                with patch.object(gw, "model_file_present", return_value=False):
                    await orch._auto_migrate_memory()

        store.backfill_missing_embeddings.assert_not_called()
        assert "deferring" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.xdist_group("caplog_slack_gw")
    async def test_missing_store_is_a_no_op(self, caplog):
        orch = _make_orchestrator()
        orch.vector_memory = None
        with caplog.at_level("DEBUG"):
            await orch._auto_migrate_memory()
        assert "vector memory not initialised" in caplog.text

    @pytest.mark.asyncio
    async def test_set_memory_migrated_delegates_to_handler(self, tmp_path):
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps({"memory": {"migrated": False}}), encoding="utf-8")
        orch = _make_orchestrator()
        with patch("kiro_crew.dashboard.handlers.memory.config_path", return_value=cfg_path):
            await orch._set_memory_migrated(True)
        assert json.loads(cfg_path.read_text(encoding="utf-8"))["memory"]["migrated"] is True


# ═══════════════════════════════════════════════════════════════════════════
# Tests: small init / notification surfaces
# ═══════════════════════════════════════════════════════════════════════════


class TestInitMcpDiscovery:
    """Configured MCP servers are logged at boot for diagnosability."""

    @pytest.mark.xdist_group("caplog_slack_gw")
    def test_configured_servers_are_listed(self, caplog):
        orch = _make_orchestrator()
        servers = [SimpleNamespace(name="builder-mcp"), SimpleNamespace(name="playwright-mcp")]
        with caplog.at_level("INFO"):
            with patch("kiro_crew.mcp_discovery.list_servers", return_value=servers):
                orch._init_mcp_discovery()
        assert "builder-mcp, playwright-mcp" in caplog.text

    def test_listing_failure_is_swallowed(self, caplog):
        orch = _make_orchestrator()
        with caplog.at_level("DEBUG", logger="kiro_crew.slack.gateway"):
            with patch(
                "kiro_crew.mcp_discovery.list_servers", side_effect=RuntimeError("boom")
            ) as listing:
                orch._init_mcp_discovery()
        listing.assert_called_once_with()
        messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.slack.gateway"]
        assert "MCP server listing failed" in messages
        assert not any(m.startswith("Configured MCP servers") for m in messages)


class TestSubagentCoalescer:
    """The lazily-built coalescer broadcasts through dashboard_state."""

    def test_broadcast_closures_route_to_dashboard_state(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        coalescer = orch._subagent_coalescer()
        assert orch._subagent_coalescer() is coalescer  # cached
        coalescer._broadcast_all("subagent_event", {"a": 1})
        coalescer._broadcast_subs("subagent_status", {"b": 2})
        ds.broadcast_ws.assert_called_once_with("subagent_event", {"a": 1})
        ds.broadcast_ws_subagent_subscribers.assert_called_once_with("subagent_status", {"b": 2})


class TestChannelLoopStallWiring:
    """A channel-bound loop's cycles are approved in the gateway, not the runner.

    Without the key threaded through, an unanswered prompt on that path records
    no evidence, so a Slack loop with a lapsed grant keeps waking and spending
    its cap while the expiry notice promises a stop.
    """

    def test_the_nudge_fire_path_passes_its_binding_key(self) -> None:
        # The turn body; ``_fire_slack_nudge`` only holds its drain section.
        src = inspect.getsource(gw.GatewayOrchestrator._fire_slack_inner_nudge)
        assert '_interactive_approval("autonudge", nudge_key=key)' in src, (
            "the Slack nudge turn does not identify its loop to the approval "
            "callback, so a stalled channel cycle records no evidence"
        )
        # `key` must be the loop's own binding key, which is what the service
        # resolves loops by -- not a channel id or a derived display name.
        assert "key = loop.slot_key" in src

    def test_the_approval_timeout_records_the_stall(self) -> None:
        src = inspect.getsource(gw.GatewayOrchestrator._interactive_approval)
        assert "notify_approval_stalled(nudge_key)" in src
        # Guarded, so non-loop consumers of this callback (cron, taskrunner,
        # subagents) are untouched by it.
        assert "if nudge_key:" in src

    def test_only_the_timeout_branch_records_a_stall(self) -> None:
        """A human answering `reject` is not evidence that nobody is there.

        An explicit denial is a decision; treating it as an unanswered prompt
        would stop a loop whose operator is present and declining one tool.
        """
        src = inspect.getsource(gw.GatewayOrchestrator._interactive_approval)
        lines = src.split("\n")
        call = next(i for i, ln in enumerate(lines) if "notify_approval_stalled" in ln)
        excepts = [i for i, ln in enumerate(lines[:call]) if ln.strip().startswith("except ")]
        assert excepts, "the stall recording is not inside an except branch"
        assert "asyncio.TimeoutError" in lines[excepts[-1]], (
            "the stall is recorded outside the approval-timeout branch, so an "
            "explicit human rejection would also stop the loop"
        )


class TestNotifyNudgeExpired:
    """Expiry wording names the bound that actually stopped the loop."""

    def test_runtime_budget_wording(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-1",
            slot_key="chat-1",
            message="keep checking",
            max_cycles=10,
            cycle_count=3,
            max_runtime_secs=60,
            created_ts=time.time() - 600,
        )
        orch._notify_nudge_expired(loop)
        title, body, _meta, _priority = _monitor_notice(ds)
        assert title == "Monitoring loop spent its time budget"
        # Its goal may be unmet, so it keeps the channel's priority and sound.
        ds.notify.assert_called_once()
        assert (
            "60s runtime budget (awake time while the gateway runs; a restart counts "
            "the time since created_ts on the wall clock)"
        ) in body
        assert "wall-clock budget" not in body

    @pytest.mark.parametrize(
        ("outcome", "title"),
        [
            (
                MonitorOutcome.SUCCESS,
                "Pull request monitor finished — review readiness reached",
            ),
            (MonitorOutcome.BUDGET, "Pull request monitor spent its budget"),
            (MonitorOutcome.BLOCKED, "Pull request monitor stopped on a terminal blocker"),
            (
                MonitorOutcome.TARGET_UNAVAILABLE,
                "Pull request monitor could not deliver an action",
            ),
        ],
    )
    def test_structured_terminal_wording(self, outcome: MonitorOutcome, title: str):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
        loop.active = False
        loop.monitor = MonitorState(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            created_ts=1.0,
            outcome=outcome,
            stopped_at=2.0,
        )

        assert orch._notify_nudge_expired(loop) is True

        assert ds.notify.call_args.args[1] == title
        assert loop.monitor.target in ds.notify.call_args.args[2]

    @pytest.mark.parametrize(
        ("outcome", "reason", "expected", "forbidden"),
        [
            (MonitorOutcome.BLOCKED, "pull_request_closed", "was closed without merging", "If"),
            (MonitorOutcome.BLOCKED, "provider_authentication", "credentials", "reopen"),
            (MonitorOutcome.BLOCKED, "provider_authorization", "permission", "reopen"),
            (MonitorOutcome.BLOCKED, "provider_setup", "`gh auth login`", "reopen"),
            (MonitorOutcome.BLOCKED, "approval_stall", "approval", "reopen"),
            (MonitorOutcome.BLOCKED, "completion_evidence_unavailable", "completion", "reopen"),
            (MonitorOutcome.BLOCKED, "session_unavailable", "conversation", "reopen"),
            (
                MonitorOutcome.BLOCKED,
                "unsupported_monitor_version",
                "Update Kiro Crew",
                "reopen",
            ),
            (MonitorOutcome.BLOCKED, "invalid_monitor_record", "record", "reopen"),
            (MonitorOutcome.BLOCKED, "future_reason", "details", "reopen"),
            (MonitorOutcome.SUCCESS, "pull_request_merged", "was merged", "review-ready"),
            (MonitorOutcome.SUCCESS, "review_ready", "ready for review", "decide the next step"),
            (MonitorOutcome.BLOCKED, "verdict_stall", "Last seen", "Nothing is wrong"),
        ],
    )
    def test_structured_notice_uses_the_recorded_reason(self, outcome, reason, expected, forbidden):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="discord:kirocrew:direct:42", message="")
        loop.active = False
        loop.monitor = MonitorState(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            created_ts=1.0,
            outcome=outcome,
            stopped_at=2.0,
            stopped_reason=reason,
        )

        orch._notify_nudge_expired(loop)

        _title, body, meta, priority = _monitor_notice(ds)
        assert expected in body
        assert forbidden not in body
        assert loop.monitor.target in body
        assert meta is None
        # Only a merge needs nothing from the user; every other stop rings.
        assert priority == ("passive" if reason == "pull_request_merged" else None)

    @pytest.mark.parametrize(
        ("kind", "target", "expected"),
        [
            (
                "github_pull_request",
                "https://github.com/acme/widgets/pull/7",
                "Kiro Crew could not find or run the gh command-line tool on this "
                "computer, or does not trust the copy it found. Install it or check where "
                "it is installed, sign in with `gh auth login`, then restart the monitor.",
            ),
            (
                "gitlab_merge_request",
                "https://gitlab.com/acme/widgets/-/merge_requests/7",
                "could not find or run the glab command-line tool",
            ),
            (
                "azure_devops_pull_request",
                "https://dev.azure.com/acme/widgets/_git/widgets/pullrequest/7",
                "The monitor's provider setup is unavailable.",
            ),
            (
                "bitbucket_pull_request",
                "https://bitbucket.org/acme/widgets/pull-requests/7",
                "The monitor's provider setup is unavailable.",
            ),
        ],
    )
    def test_a_setup_stop_names_the_provider_tool_and_its_fix(self, kind, target, expected):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
        loop.active = False
        loop.monitor = MonitorState(
            kind=kind,
            target=target,
            objective="review_ready",
            created_ts=1.0,
            outcome=MonitorOutcome.BLOCKED,
            stopped_at=2.0,
            stopped_reason="provider_setup",
        )

        orch._notify_nudge_expired(loop)

        assert ds.notify.call_args.args[1] == "Pull request monitor stopped on a terminal blocker"
        body = ds.notify.call_args.args[2]
        assert expected in body
        assert target in body

    def test_a_stalled_suppressed_red_is_not_described_as_fine(self):
        """The dominant stall is an ALREADY-ALERTED red, so the copy must not deny it.

        A watch reaches twelve identical ticks most easily when the subject is
        actionable, was alerted once, and is inside its re-alert interval -- the
        engine tests build exactly that. Telling that reader "nothing is wrong with
        the pull request" is false precisely when the stall is most likely, so the
        notice names the verdict it kept reaching instead of characterising it.
        """
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
        loop.active = False
        loop.monitor = MonitorState(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            created_ts=1.0,
            outcome=MonitorOutcome.BLOCKED,
            stopped_at=2.0,
            stopped_reason="verdict_stall",
            last_observation_reason_code="checks_failed",
        )

        orch._notify_nudge_expired(loop)

        body = ds.notify.call_args.args[2]
        assert "checks_failed" in body
        assert "Nothing is wrong" not in body

    def test_the_rendered_thresholds_are_the_ones_that_tripped_the_stall(self):
        """Drive a REAL stall through the engine, then read the notice it produces.

        The other stall cases here hand the notifier a state with the reason already
        set, which pins the copy but not its provenance: nothing would notice if the
        sentence rendered a different threshold from the one that actually retired
        the watch. This runs the production decision path until it stops, takes the
        reason that path recorded, and asserts BOTH numbers in the notice are the
        constants the trip used.
        """
        from kiro_crew.monitoring.decision import decide_monitor, monitor_stall_reason

        state = MonitorState(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            created_ts=1_000.0,
            last_fingerprint="red-1",
            last_wake_fingerprint="red-1",
            coalesce_alerted={"red-1": 1_000.0},
        )
        observation = MonitorObservation(
            "red-1",
            MonitorObservationStatus.ACTIONABLE,
            reason_code="checks_failed",
        )
        now = 1_100.0
        for _ in range(DEFAULT_MONITOR_STALL_TICKS):
            # The probe writer records the observation's code before the decision
            # branch runs (`autonudge.py` staged_state.last_observation_reason_code,
            # and the same line in `monitoring/shadow.py`). The engine does not, so a
            # test that called only the engine would render the empty fallback and
            # prove nothing about what a real stall notice says.
            state.last_observation_reason_code = observation.reason_code
            outcome = decide_monitor(state, observation, now=now)
            now += DEFAULT_MONITOR_CADENCE_SECS
        reason = monitor_stall_reason(state, now=now - DEFAULT_MONITOR_CADENCE_SECS)
        assert reason, f"the engine did not record a stall; last decision {outcome.decision}"

        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
        loop.active = False
        state.outcome = MonitorOutcome.BLOCKED
        state.stopped_reason = reason
        state.stopped_at = now
        loop.monitor = state

        orch._notify_nudge_expired(loop)

        body = ds.notify.call_args.args[2]
        assert str(DEFAULT_MONITOR_STALL_TICKS) in body
        assert str(DEFAULT_MONITOR_STALL_MIN_SECS // 60) in body
        assert "checks_failed" in body

    def test_every_blocking_stop_reason_has_its_own_copy(self):
        """A reason added to the model must not fall through to the generic copy.

        The enumeration above is written by hand, so it goes stale in silence: a
        new ``MONITOR_STOP_*`` value simply starts rendering the catch-all, which
        reads as "resolve the reported problem" for a subject that may have none.
        This derives the list from the module instead, so adding a constant fails
        HERE rather than in front of a user.

        The exclusions are reasons that never reach this branch, each for a stated
        structural reason -- not a list to append to when a case is inconvenient.
        """
        from kiro_crew.monitoring import models as monitor_models

        handled_by_an_outcome_branch = {
            monitor_models.MONITOR_STOP_RUNTIME_BUDGET,
            monitor_models.MONITOR_STOP_AGENT_TURN_BUDGET,
            monitor_models.MONITOR_STOP_TOKEN_BUDGET,
            monitor_models.MONITOR_STOP_PROVIDER_ERROR_BUDGET,
        }
        never_a_blocker = {
            monitor_models.MONITOR_STOP_USER,
            monitor_models.MONITOR_STOP_AGENT,
            monitor_models.MONITOR_STOP_SESSION_CLOSE,
        }
        reasons = (
            {
                value
                for name, value in vars(monitor_models).items()
                if name.startswith("MONITOR_STOP_") and isinstance(value, str)
            }
            - handled_by_an_outcome_branch
            - never_a_blocker
        )
        assert reasons, "no stop reasons discovered -- the naming convention moved"

        generic = "resolve the reported problem"
        for reason in sorted(reasons):
            orch = _make_orchestrator()
            ds = _mock_dashboard_state()
            orch.dashboard_state = ds
            loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
            loop.active = False
            loop.monitor = MonitorState(
                kind="github_pull_request",
                target="https://github.com/acme/widgets/pull/7",
                objective="review_ready",
                created_ts=1.0,
                outcome=MonitorOutcome.BLOCKED,
                stopped_at=2.0,
                stopped_reason=reason,
            )

            orch._notify_nudge_expired(loop)

            body = ds.notify.call_args.args[2]
            assert generic not in body, f"{reason} falls through to the generic copy"

    def test_budget_notice_explains_how_to_continue(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
        loop.active = False
        loop.monitor = MonitorState(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            created_ts=1.0,
            outcome=MonitorOutcome.BUDGET,
            stopped_at=2.0,
        )

        assert orch._notify_nudge_expired(loop) is True

        assert "Start a new watch with a larger budget" in ds.notify.call_args.args[2]

    @pytest.mark.parametrize(
        "target",
        [
            "https://github.com/acme/" + _NOTICE_TOKEN + "/pull/7",
            "https://example.com/?data=%67%68%70%5F" + _NOTICE_TOKEN[4:],
            _NOTICE_TOKEN,
        ],
    )
    def test_structured_notice_redacts_unsafe_retained_target(self, target):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(id="monitor-1", slot_key="chat-1", message="")
        loop.active = False
        loop.monitor = MonitorState(
            kind="github_pull_request",
            target=target,
            objective="review_ready",
            created_ts=1.0,
            outcome=MonitorOutcome.SUCCESS,
            stopped_at=2.0,
            stopped_reason="pull_request_merged",
        )

        orch._notify_nudge_expired(loop)

        _title, body, _meta, _priority = _monitor_notice(ds)
        assert "was merged" in body
        assert target not in body
        assert "ghp_" not in body
        assert "REDACTED" in body

    def test_cycle_cap_wording(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-2",
            slot_key="chat-2",
            message="keep checking",
            max_cycles=4,
            cycle_count=4,
        )
        assert orch._notify_nudge_expired(loop) is True
        assert ds.notify.call_args.args[1] == "Monitoring loop hit its cycle cap"

    @pytest.mark.parametrize(
        ("stop", "pending", "expected_title"),
        [
            (
                {"max_runtime_secs": 60, "created_ts": 1.0, "stopped_reason": "runtime_budget"},
                "",
                "Monitoring loop spent its time budget",
            ),
            (
                {"max_cycles": 4, "cycle_count": 4, "stopped_reason": "cycle_cap"},
                "",
                "Monitoring loop hit its cycle cap",
            ),
            (
                {"stopped_reason": CONSECUTIVE_FAILURE_REASON},
                "",
                "Monitoring loop stopped — its cycles kept failing",
            ),
            (
                {"max_cycles": 4, "cycle_count": 4, "stopped_reason": "cycle_cap"},
                "success",
                "Monitoring loop finished — what it was watching is done",
            ),
        ],
    )
    def test_a_stop_notice_names_the_pull_request_its_loop_watched(
        self, stop, pending, expected_title
    ):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-named-subject",
            slot_key="chat-5",
            message="watch https://github.com/acme/widgets/pull/42 until green",
            gate=True,
            monitor=MonitorState(
                kind="gh-pr",
                target="acme/widgets#42",
                objective="watch until green",
                created_ts=0.0,
                terminal_pending=pending,
            ),
            **stop,
        )

        assert orch._notify_nudge_expired(loop) is True

        title, body, _meta, _priority = _monitor_notice(ds)
        assert title == expected_title
        assert body.endswith("\n\nacme/widgets#42")

    def test_a_gated_loop_notice_redacts_a_credential_in_its_subject(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        subject = "acme/" + _NOTICE_TOKEN + "#7"
        loop = NudgeLoop(
            id="loop-credential-subject",
            slot_key="chat-6",
            message="watch https://github.com/acme/" + _NOTICE_TOKEN + "/pull/7",
            max_runtime_secs=60,
            created_ts=1.0,
            stopped_reason="runtime_budget",
            gate=True,
            monitor=MonitorState(
                kind="gh-pr",
                target=subject,
                objective="watch until green",
                created_ts=0.0,
            ),
        )

        assert orch._notify_nudge_expired(loop) is True

        _title, body, _meta, _priority = _monitor_notice(ds)
        assert subject not in body
        assert "ghp_" not in body
        assert "REDACTED" in body

    def test_a_terminal_subject_outranks_the_wall_clock_budget(self):
        """Terminal outranks EVERY early-stop reading, not just the cap.

        Removing the cap guard was not enough: the runtime-budget branch is evaluated
        before the terminal one, so a merge landing after the wall-clock budget expired
        was reported as "its budget ran out without reporting done, its goal may still be
        unmet" about a finished subject. The rule is expressed once now, as a ``terminal``
        flag the earlier branches defer to.
        """
        from kiro_crew.autonudge import MONITOR_TERMINAL_REASON

        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-terminal-past-budget",
            slot_key="chat-4",
            message="watch https://github.com/acme/widgets/pull/42 until green",
            max_cycles=0,
            cycle_count=7,
            max_runtime_secs=60,
            created_ts=time.time() - 600,
            stopped_reason=MONITOR_TERMINAL_REASON,
        )
        orch._notify_nudge_expired(loop)
        title, _body, _meta, priority = _monitor_notice(ds)
        assert "time budget" not in title, "a finished subject is not a spent budget"
        assert title == "Monitoring loop finished — it reported done"
        # A goal that reported done needs nothing from the user now: it keeps the
        # channel's priority (badge, banner) but plays no sound.
        assert priority is None
        assert ds.notification_bus.push.call_args.args[0].no_sound is True

    def test_a_terminal_subject_outranks_the_cycle_cap(self):
        """A merge that lands ON the capping delivery must not read as an unmet goal.

        The delivery carrying the terminal news increments ``cycle_count`` before the
        settlement records ``stopped_reason`` -- deliberately, so a cancelled write
        cannot lose the turn's accounting. So a pull request merging on the delivery
        that reaches ``max_cycles`` made ``capped_out`` true, the terminal branch was
        skipped, and the operator was told the goal was possibly unmet and to restart
        a watch whose subject had merged.
        """
        from kiro_crew.autonudge import MONITOR_TERMINAL_REASON

        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-terminal-at-cap",
            slot_key="chat-3",
            message="watch https://github.com/acme/widgets/pull/42 until green",
            max_cycles=4,
            cycle_count=4,
            stopped_reason=MONITOR_TERMINAL_REASON,
        )
        orch._notify_nudge_expired(loop)
        title, _body, _meta, priority = _monitor_notice(ds)
        assert "cycle cap" not in title, "a finished subject is terminal, cap or no cap"
        assert title == "Monitoring loop finished — it reported done"
        assert priority is None
        assert ds.notification_bus.push.call_args.args[0].no_sound is True

    @pytest.mark.parametrize(
        ("pending", "delivered", "expected_title", "expected_body"),
        [
            ("success", "", "Monitoring loop finished — what it was watching is done", "merged"),
            ("", "success", "Monitoring loop finished — what it was watching is done", "merged"),
            (
                "blocked",
                "",
                "Monitoring loop stopped — its subject was closed unmerged",
                "WITHOUT",
            ),
            (
                "",
                "blocked",
                "Monitoring loop stopped — its subject was closed unmerged",
                "WITHOUT",
            ),
        ],
    )
    def test_an_owed_legacy_terminal_turn_outranks_the_cycle_cap(
        self, pending, delivered, expected_title, expected_body
    ):
        """A gated legacy loop keeps terminal truth even when its cap wins the race."""
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id=f"loop-owed-{pending or delivered}",
            slot_key="slack:C123:456.789",
            message="watch https://github.com/acme/widgets/pull/42 until green",
            max_cycles=4,
            cycle_count=4,
            stopped_reason="cycle_cap",
            gate=True,
            monitor=MonitorState(
                kind="gh-pr",
                target="acme/widgets#42",
                objective="watch until green",
                created_ts=0.0,
                terminal_pending=pending,
                terminal_delivered=delivered,
            ),
        )

        assert orch._notify_nudge_expired(loop) is True

        title, body, _meta, priority = _monitor_notice(ds)
        assert title == expected_title
        assert expected_body in body
        # The merge lands in the feed only; closed-unmerged still rings.
        assert priority == ("passive" if (pending or delivered) == "success" else None)

    @pytest.mark.parametrize(
        ("outcome", "expected_title"),
        [
            ("success", "Patrol finished — every task was accepted"),
            ("blocked", "Patrol finished — some tasks were not accepted"),
        ],
    )
    def test_a_finished_work_ledger_patrol_names_tasks_not_a_pull_request(
        self, outcome, expected_title
    ):
        """Both ends of a closed board land passive: no banner, sound, badge or push.

        The conductor closed every item itself and reported in its own chat, and
        the not-accepted end counts items abandoned long before this finish.
        """
        from kiro_crew.autonudge import MONITOR_TERMINAL_REASON
        from kiro_crew.monitoring.models import MonitorOutcome

        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id=f"loop-ledger-{outcome}",
            slot_key="chat-ledger",
            message="patrol the work ledger",
            cycle_count=3,
            stopped_reason=MONITOR_TERMINAL_REASON,
            gate=True,
            monitor=MonitorState(
                kind="work-ledger",
                target="chat-ledger",
                objective="patrol the work ledger",
                created_ts=0.0,
                outcome=MonitorOutcome(outcome),
            ),
        )

        assert orch._notify_nudge_expired(loop) is True

        title, body, _meta, got_priority = _monitor_notice(ds)
        assert title == expected_title
        assert "pull request" not in body.lower()
        assert got_priority == "passive"

    @pytest.mark.parametrize("owed", ["success", "blocked"])
    def test_a_channel_conductors_owed_patrol_finish_lands_passive(self, owed):
        """A Slack conductor's patrol settles through an owed turn, not an outcome."""
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id=f"loop-ledger-owed-{owed}",
            slot_key="slack:C123:456.792",
            message="patrol the work ledger",
            max_cycles=4,
            cycle_count=4,
            stopped_reason="cycle_cap",
            gate=True,
            monitor=MonitorState(
                kind="work-ledger",
                target="slack:C123:456.792",
                objective="patrol the work ledger",
                created_ts=0.0,
                terminal_pending=owed,
            ),
        )

        assert orch._notify_nudge_expired(loop) is True

        title, _body, _meta, got_priority = _monitor_notice(ds)
        assert title.startswith("Patrol finished")
        assert got_priority == "passive"

    def test_a_work_ledger_patrol_stopped_short_keeps_the_channel_priority(self):
        """The runaway backstop stops a patrol whose board may still be open: it rings."""
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-ledger-budget",
            slot_key="chat-ledger",
            message="patrol the work ledger",
            cycle_count=9,
            max_runtime_secs=60,
            created_ts=time.time() - 600,
            gate=True,
            monitor=MonitorState(
                kind="work-ledger",
                target="chat-ledger",
                objective="patrol the work ledger",
                created_ts=0.0,
            ),
        )

        assert orch._notify_nudge_expired(loop) is True

        title, _body, _meta, got_priority = _monitor_notice(ds)
        assert title == "Monitoring loop spent its time budget"
        assert got_priority is None
        ds.notify.assert_called_once()

    def test_a_legacy_cap_with_no_owed_turn_still_reports_the_cap(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-genuine-cap",
            slot_key="slack:C123:456.791",
            message="watch https://github.com/acme/widgets/pull/44 until green",
            max_cycles=4,
            cycle_count=4,
            stopped_reason="cycle_cap",
            gate=True,
            monitor=MonitorState(
                kind="gh-pr",
                target="acme/widgets#44",
                objective="watch until green",
                created_ts=0.0,
                terminal_pending="",
            ),
        )

        assert orch._notify_nudge_expired(loop) is True

        assert ds.notify.call_args.args[1] == "Monitoring loop hit its cycle cap"

    def test_approval_stall_names_its_own_remedy(self):
        """A stalled loop must not be reported as a cap it never reached.

        The remedy differs in kind — restore the authorization, do not raise a
        bound — so the cap wording would send the operator to change a setting
        that was never the problem.
        """
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-3",
            slot_key="chat-3",
            message="keep checking",
            max_cycles=24,
            cycle_count=3,
            stopped_reason=APPROVAL_STALL_REASON,
        )
        orch._notify_nudge_expired(loop)
        title, body, _meta, _priority = _monitor_notice(ds)
        assert title == "Monitoring loop stopped — it could not get tool approval"
        # A loop that stopped short of its goal keeps the channel's priority and sound.
        ds.notify.assert_called_once()
        assert "cycle cap" not in body
        assert "auto-approve" in body
        # Both causes get their own remedy. The evidence is slot-level, so this
        # stop also fires when the operator was merely away from a prompt while
        # auto-approve was perfectly healthy; telling them to re-enable it would
        # send them to change a setting that was never off.
        assert "away" in body
        assert "restart the loop" in body

    def test_consecutive_failure_names_its_own_remedy(self):
        """Failing cycles must not be reported as a cap the loop never hit.

        Before this branch the stop fell through to the final ``else`` ("hit its
        cycle cap" / "raise the cap"), telling the operator to raise a bound that
        was never the problem. The cause is the loop's own cycles dying, so the
        remedy is to look at the error and restart.
        """
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-cf",
            slot_key="chat-5",
            message="keep checking",
            max_cycles=24,
            cycle_count=5,
            stopped_reason=CONSECUTIVE_FAILURE_REASON,
        )
        orch._notify_nudge_expired(loop)
        title = ds.notify.call_args.args[1]
        body = ds.notify.call_args.args[2]
        assert title == "Monitoring loop stopped — its cycles kept failing"
        assert "cycle cap" not in body
        assert "restart the loop" in body and "wait for the limit to reset" in body

    def test_model_refused_names_its_own_remedy(self):
        """A refused cycle is reported as a refusal, with the refusal's remedies.

        Falling through to the final ``else`` would tell the operator to raise a
        cap the loop never hit. The cause is the model declining the prompt, so
        the remedy is to reword, switch model or configure a fallback.
        """
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-mr",
            slot_key="chat-5",
            message="patrol the ledger",
            max_cycles=24,
            cycle_count=3,
            stopped_reason=MODEL_REFUSED_REASON,
        )
        orch._notify_nudge_expired(loop)
        title = ds.notify.call_args.args[1]
        body = ds.notify.call_args.args[2]
        assert title == "Monitoring loop stopped — the model declined its last cycle"
        assert "cycle cap" not in body
        assert "agent.refusal_fallback_model" in body
        assert "restart the loop" in body

    def test_cycle_cap_outranks_a_stall(self):
        """Ranked below the two bounds, matching _timer's evaluation order."""
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        orch.dashboard_state = ds
        loop = NudgeLoop(
            id="loop-4",
            slot_key="chat-4",
            message="keep checking",
            max_cycles=4,
            cycle_count=4,
            stopped_reason=APPROVAL_STALL_REASON,
        )
        assert orch._notify_nudge_expired(loop) is True
        assert ds.notify.call_args.args[1] == "Monitoring loop hit its cycle cap"

    def test_no_dashboard_state_is_a_no_op(self):
        orch = _make_orchestrator()
        orch.dashboard_state = None
        assert (
            orch._notify_nudge_expired(NudgeLoop(id="l", slot_key="chat-3", message="m")) is False
        )


class TestPersistSlotTitle:
    """Title persistence is skipped when there is no conversation log."""

    @pytest.mark.asyncio
    async def test_missing_conversation_log_skips_write(self):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        ds.conversation_log = None
        orch.dashboard_state = ds
        slot = MagicMock()
        slot.key = "chat-1"
        with patch("asyncio.to_thread", AsyncMock()) as to_thread:
            await orch._persist_slot_title(slot)
        to_thread.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_write_failure_is_best_effort(self, caplog):
        orch = _make_orchestrator()
        ds = _mock_dashboard_state()
        conv = MagicMock()
        conv.set_title = MagicMock(side_effect=RuntimeError("disk full"))
        ds.conversation_log = conv
        orch.dashboard_state = ds
        slot = MagicMock()
        slot.key = "chat-1"
        slot.title = "💓 something"
        with caplog.at_level("WARNING"):
            await orch._persist_slot_title(slot)  # must not raise
        assert "failed to persist slot title" in caplog.text


# ═══════════════════════════════════════════════════════════════════════════
# Tests: OPTIONS bookkeeping + cron subagent response delivery
# ═══════════════════════════════════════════════════════════════════════════


class TestRememberOptions:
    """Recording a posted OPTIONS control is best-effort."""

    @pytest.mark.xdist_group("caplog_slack_gw")
    def test_record_failure_is_swallowed(self, caplog):
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        with caplog.at_level("DEBUG"):
            with patch.object(gw, "remember_slack_options", side_effect=RuntimeError("store busy")):
                orch._remember_options("cron:j1", "C1", "111.1", ["A", "B"], [{}], "Options")
        assert "Failed to record OPTIONS control" in caplog.text

    def test_no_ts_or_choices_records_nothing(self):
        orch = _make_orchestrator()
        orch.dashboard_state = SimpleNamespace(_slack_options_by_key={})
        orch._remember_options("cron:j1", "C1", "", ["A"], [{}], "Options")
        orch._remember_options("cron:j1", "C1", "111.1", [], [{}], "Options")
        assert options_records(orch.dashboard_state, "cron:j1") == ()
        # The same call with both a ts and choices does record, so the
        # absence above is the guard and not a store that never fills.
        orch._remember_options("cron:j1", "C1", "111.1", ["A"], [{}], "Options")
        recorded = options_records(orch.dashboard_state, "cron:j1")
        assert [(p.channel, p.ts, p.choices) for p in recorded] == [("C1", "111.1", ("A",))]


class TestDeliverCronResponse:
    """A cron session's post-subagent response routes to Slack."""

    @pytest.mark.asyncio
    async def test_unresolvable_channel_returns_false(self, caplog):
        orch = _make_orchestrator()
        orch.slack = _mock_slack()
        sessions = MagicMock()
        sessions.get_channel = MagicMock(return_value="")
        sessions.get_thread = MagicMock(return_value=None)
        orch.sessions = sessions
        orch._open_dm_with_retry = AsyncMock(return_value=None)
        with caplog.at_level("WARNING"):
            assert await orch._deliver_cron_response("cron:j1", "done") is False
        orch._open_dm_with_retry.assert_awaited_once()
        assert "no channel resolved" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.xdist_group("caplog_slack_gw")
    async def test_options_post_failure_still_delivers_text(self, caplog):
        orch = _make_orchestrator()
        slack = _mock_slack()
        slack.post_blocks = AsyncMock(side_effect=RuntimeError("block kit rejected"))
        orch.slack = slack
        sessions = MagicMock()
        sessions.get_channel = MagicMock(return_value="C1")
        sessions.get_thread = MagicMock(return_value="111.1")
        orch.sessions = sessions
        with caplog.at_level("DEBUG"):
            ok = await orch._deliver_cron_response(
                "cron:j1", "All done.\n\n[OPTIONS: Merge it now | Hold off]"
            )
        assert ok is True
        assert slack.post_message.await_count >= 1
        assert slack.post_message.await_args.args[0] == "C1"
        assert "failed to post OPTIONS blocks" in caplog.text

    @pytest.mark.asyncio
    async def test_silent_and_empty_text_short_circuit(self):
        orch = _make_orchestrator()
        orch.slack = _mock_slack()
        orch.sessions = MagicMock()
        assert await orch._deliver_cron_response("cron:j1", "x", silent=True) is False
        assert await orch._deliver_cron_response("cron:j1", "   ") is False
        orch.slack.post_message.assert_not_awaited()
