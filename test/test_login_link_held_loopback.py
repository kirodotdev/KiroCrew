"""A login link names the loopback address this gateway holds.

``localhost`` resolves to both loopback families, and the gateway makes one attempt
at the family it was not told to bind. The listener's documented rule is that a
credential goes to a name only while this gateway holds every family the name
reaches. When another process holds the other family's address, the name reaches
that process on one family, so every ``?token=`` link -- the startup link and its
auto-open, ``kirocrew token``, the restart banner, the Slack and channel fallbacks
-- names the literal the gateway holds instead.

Nothing changes when both families are held, when this host has no such family
(no process can be reached there), or when a dashboard URL is configured.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import io
import json
import logging
import socket
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from slack_gateway_helpers import _restore_update_check_cache  # noqa: F401
from slack_gateway_helpers import _make_orchestrator, stop_after_boot

from kiro_crew.dashboard import server as dashboard_server
from kiro_crew.dashboard import urls
from kiro_crew.instances import run_marker
from kiro_crew.testing.wait import await_until, finished

SESSION = "s3ss10n-value"


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_config_dir_memo", None, raising=False)
    monkeypatch.delenv("KIROCREW_PORT", raising=False)
    return tmp_path


def _v6_loopback_bindable() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@contextlib.contextmanager
def _another_process_on_v6_loopback() -> Iterator[int]:
    """Hold ``[::1]:<port>`` the way an unrelated listener would, and yield the port."""
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind(("::1", 0))
        sock.listen(1)
        yield int(sock.getsockname()[1])
    finally:
        sock.close()


def _listener_records(caplog: pytest.LogCaptureFixture, level: int, port: int) -> list[str]:
    """This test's second-listener lines: the gateway's logger, this port, *level*."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == dashboard_server.logger.name
        and record.levelno == level
        and "second loopback listener" in record.getMessage()
        and f"]:{port} " in record.getMessage()
    ]


def _record_path(port: int) -> Path:
    return run_marker._run_dir() / f"gateway-{port}.login-host"


# Both through ``getattr``: prove.py runs these tests against the base's modules
# too, where neither exists, and each test must then fail on its assertions.
def _record(port: int, address: str) -> None:
    """Write the record the gateway writes, with the gateway's own writer."""
    write = getattr(run_marker, "write_login_host", None)
    if write is not None:
        write(port, address)


def _link_host(host: str, port: int) -> str:
    pick = getattr(urls, "login_link_host", None)
    return str(pick(host, port)) if pick is not None else host


class TestTheSecondBindOutcome:
    """What the one attempt at the other family records, and what it logs."""

    @pytest.mark.asyncio
    @pytest.mark.skipif(not _v6_loopback_bindable(), reason="needs a bindable [::1]")
    async def test_a_held_v6_loopback_moves_links_to_the_v4_literal(
        self, home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with (
            _another_process_on_v6_loopback() as port,
            caplog.at_level(logging.INFO, logger=dashboard_server.logger.name),
        ):
            result = await dashboard_server._start_secondary_loopback_site(
                mock.Mock(), port, "127.0.0.1"
            )
            assert result is None
            assert _link_host("localhost", port) == "127.0.0.1"

        warnings = _listener_records(caplog, logging.WARNING, port)
        assert len(warnings) == 1, caplog.records
        assert f"[::1]:{port}" in warnings[0]
        assert "127.0.0.1" in warnings[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("primary", "refusal", "link_host"),
        [
            pytest.param("127.0.0.1", errno.EADDRINUSE, "127.0.0.1", id="v4-primary-in-use"),
            pytest.param("::1", errno.EADDRINUSE, "[::1]", id="v6-primary-in-use"),
            pytest.param("0.0.0.0", errno.EADDRINUSE, "127.0.0.1", id="v4-wildcard-in-use"),
            pytest.param("::", errno.EADDRINUSE, "[::1]", id="v6-wildcard-in-use"),
            # What Windows raises when the holder took the address with
            # SO_EXCLUSIVEADDRUSE: EACCES, from WSAEACCES (10013); the raw code too.
            pytest.param("127.0.0.1", errno.EACCES, "127.0.0.1", id="access-denied"),
            pytest.param("127.0.0.1", 10013, "127.0.0.1", id="windows-exclusive-holder"),
        ],
    )
    async def test_a_refused_bind_names_the_held_literal_and_warns(
        self,
        home: Path,
        caplog: pytest.LogCaptureFixture,
        primary: str,
        refusal: int,
        link_host: str,
    ) -> None:
        with (
            mock.patch.object(
                dashboard_server, "_bind_once", side_effect=OSError(refusal, "refused")
            ),
            caplog.at_level(logging.INFO, logger=dashboard_server.logger.name),
        ):
            assert (
                await dashboard_server._start_secondary_loopback_site(mock.Mock(), 7811, primary)
                is None
            )

        assert _link_host("localhost", 7811) == link_host
        assert len(_listener_records(caplog, logging.WARNING, 7811)) == 1
        assert _listener_records(caplog, logging.INFO, 7811) == []

    @pytest.mark.asyncio
    async def test_a_bound_site_that_cannot_start_names_the_held_literal(
        self, home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The bind succeeded and the site did not start: the socket is closed, so
        # this gateway does not hold the address, as with a refused bind.
        sock = MagicMock()
        with (
            mock.patch.object(dashboard_server, "_bind_once", return_value=sock),
            mock.patch.object(web, "SockSite", side_effect=RuntimeError("site refused")),
            caplog.at_level(logging.INFO, logger=dashboard_server.logger.name),
        ):
            assert (
                await dashboard_server._start_secondary_loopback_site(
                    mock.Mock(), 7811, "127.0.0.1"
                )
                is None
            )

        sock.close.assert_called_once_with()
        assert _link_host("localhost", 7811) == "127.0.0.1"
        assert len(_listener_records(caplog, logging.WARNING, 7811)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "absent",
        [
            pytest.param(OSError(errno.EADDRNOTAVAIL, "not available"), id="no-such-address"),
            pytest.param(OSError(errno.EAFNOSUPPORT, "not supported"), id="no-such-family"),
            pytest.param(socket.gaierror(-9, "family not supported"), id="unresolvable"),
        ],
    )
    async def test_a_family_this_host_lacks_leaves_links_on_localhost(
        self, home: Path, caplog: pytest.LogCaptureFixture, absent: OSError
    ) -> None:
        # No process can listen on an address the host does not have, so the name
        # reaches only this gateway and nothing about the links changes.
        with (
            mock.patch.object(dashboard_server, "_bind_once", side_effect=absent),
            caplog.at_level(logging.INFO, logger=dashboard_server.logger.name),
        ):
            assert (
                await dashboard_server._start_secondary_loopback_site(
                    mock.Mock(), 7811, "127.0.0.1"
                )
                is None
            )

        assert _link_host("localhost", 7811) == "localhost"
        assert not _record_path(7811).exists()
        assert _listener_records(caplog, logging.WARNING, 7811) == []
        assert len(_listener_records(caplog, logging.INFO, 7811)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("primary", ["127.0.0.1", "0.0.0.0"])
    async def test_both_families_held_leaves_links_on_localhost(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, primary: str
    ) -> None:
        # The bind is injected so no host capability gates the case: it hands back
        # a live v4 socket while the helper treats it as the counterpart family.
        # A record an earlier generation left on this port is cleared on the way.
        app = web.Application()
        runner = web.AppRunner(app)
        await runner.setup()
        try:

            def _bound(_host: str, _port: int) -> socket.socket:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.bind(("127.0.0.1", 0))
                sock.listen(16)
                return sock

            monkeypatch.setattr(dashboard_server, "_bind_once", _bound)
            _record(7811, "127.0.0.1")
            assert _link_host("localhost", 7811) == "127.0.0.1"

            result = await dashboard_server._start_secondary_loopback_site(runner, 7811, primary)

            assert result is not None and result.address == "::1"
            assert _link_host("localhost", 7811) == "localhost"
            assert not _record_path(7811).exists()
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("primary", [pytest.param("192.168.1.5", id="interface-address")])
    async def test_a_primary_with_no_counterpart_clears_a_left_record(
        self, home: Path, primary: str
    ) -> None:
        _record(7811, "127.0.0.1")
        assert _link_host("localhost", 7811) == "127.0.0.1"
        with mock.patch.object(dashboard_server, "_bind_once") as bind:
            assert (
                await dashboard_server._start_secondary_loopback_site(mock.Mock(), 7811, primary)
                is None
            )
        bind.assert_not_called()
        assert _link_host("localhost", 7811) == "localhost"

    def test_a_second_listener_lost_for_good_moves_links_to_the_held_literal(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The Windows guard's terminal action: the address was bound at boot and
        # cannot be bound again, so it is treated as held by another process.
        secondary = dashboard_server.SecondaryLoopback(address="::1", site=MagicMock())
        state = SimpleNamespace(_listener_guard=MagicMock(), _secondary_listener_guard=None)
        monkeypatch.setattr(dashboard_server, "_withdraw_listener_sidecar", lambda s, which: True)

        dashboard_server._secondary_listener_given_up(state, 7811, secondary, "rebind refused")

        assert _link_host("localhost", 7811) == "127.0.0.1"
        state._listener_guard.request_exit.assert_not_called()

    def test_the_record_goes_with_the_run_marker(self, home: Path) -> None:
        _record(7811, "127.0.0.1")
        assert _link_host("localhost", 7811) == "127.0.0.1"
        run_marker.clear_marker(7811)
        assert not _record_path(7811).exists()
        assert _link_host("localhost", 7811) == "localhost"


class TestLoginLinkHost:
    def test_no_record_keeps_localhost(self, home: Path) -> None:
        assert _link_host("localhost", 7811) == "localhost"

    def test_a_v6_literal_is_bracketed_for_the_url(self, home: Path) -> None:
        _record(7811, "::1")
        assert _link_host("localhost", 7811) == "[::1]"

    def test_the_record_is_per_port(self, home: Path) -> None:
        _record(7811, "127.0.0.1")
        assert _link_host("localhost", 7811) == "127.0.0.1"
        assert _link_host("localhost", 7812) == "localhost"

    def test_a_record_naming_anything_else_is_ignored(self, home: Path) -> None:
        _record(7811, "127.0.0.1")
        assert _link_host("localhost", 7811) == "127.0.0.1"
        _record_path(7811).write_text("dash.example\n", encoding="utf-8")
        assert _link_host("localhost", 7811) == "localhost"

    @pytest.mark.parametrize(
        "host", ["dash.example", "kirocrew.localhost", "127.0.0.1", "box.example-tailnet.ts.net"]
    )
    def test_any_other_host_is_left_as_given(self, home: Path, host: str) -> None:
        # A configured or derived host is the operator's choice; only the default
        # name is replaced.
        _record(7811, "127.0.0.1")
        assert _link_host(host, 7811) == host


_FORWARD_SPECS = [
    pytest.param(
        "127.0.0.1",
        '-o ExitOnForwardFailure=yes -L 127.0.0.1:7811:127.0.0.1:7811 -L "[::1]:7811:127.0.0.1:7811"',
        id="v4",
    ),
    pytest.param(
        "::1",
        '-o ExitOnForwardFailure=yes -L "127.0.0.1:7811:[::1]:7811" -L "[::1]:7811:[::1]:7811"',
        id="v6",
    ),
]


class TestTheForwardTarget:
    """A forwarded link: the laptop's end stays ``localhost``, this host's end follows."""

    @staticmethod
    def _lines(monkeypatch: pytest.MonkeyPatch, *, ssh: bool, ssm: bool) -> str:
        monkeypatch.setattr(urls, "is_ssh_session", lambda: ssh)
        monkeypatch.setattr(urls, "is_ssm_session", lambda: ssm)
        monkeypatch.setattr(urls, "ssh_server_address", lambda: "box.example")
        monkeypatch.setattr(urls, "machine_hostname", lambda: "box")
        monkeypatch.setattr(urls, "_resolve_hostname_bounded", lambda _name: "10.0.0.5")
        monkeypatch.setattr(urls, "devspaces_proxy_url", lambda _port: None)
        return "\n".join(
            urls.format_dashboard_urls(f"http://localhost:7811?token={SESSION}", port=7811)
        )

    @pytest.mark.parametrize(
        ("ssh", "ssm", "line"),
        [
            pytest.param(True, False, "Dashboard: ssh -N {} box.example", id="ssh"),
            pytest.param(False, True, "Forward:   ssh -N {} <the host", id="ssm"),
            pytest.param(False, False, "Remote:    ssh -N {} box", id="remote-hint"),
        ],
    )
    # A bracketed target is double-quoted: zsh refuses an unquoted ``[::1]`` as
    # an unmatched glob, and cmd.exe does not honour single quotes.
    @pytest.mark.parametrize(("held", "spec"), _FORWARD_SPECS)
    def test_the_forward_names_the_held_literal(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        ssh: bool,
        ssm: bool,
        line: str,
        held: str,
        spec: str,
    ) -> None:
        _record(7811, held)
        printed = self._lines(monkeypatch, ssh=ssh, ssm=ssm)
        assert line.format(spec) in printed, printed
        assert ":localhost:" not in printed
        if ssh:
            assert f"http://localhost:7811?token={SESSION}" in printed
        elif ssm:
            assert f"http://127.0.0.1:7811?token={SESSION}" in printed

    @pytest.mark.parametrize(
        ("ssh", "ssm"),
        [
            pytest.param(True, False, id="ssh"),
            pytest.param(False, True, id="ssm"),
            pytest.param(False, False, id="remote-hint"),
        ],
    )
    def test_with_both_families_held_the_forward_is_unchanged(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, ssh: bool, ssm: bool
    ) -> None:
        printed = self._lines(monkeypatch, ssh=ssh, ssm=ssm)
        assert (
            'ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:7811:127.0.0.1:7811 -L "[::1]:7811:127.0.0.1:7811"'
            in printed
        ), printed

    @pytest.mark.parametrize(("held", "spec"), _FORWARD_SPECS)
    def test_the_doctor_hint_forwards_to_the_held_literal(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        held: str,
        spec: str,
    ) -> None:
        from kiro_crew.doctor_checks import services

        monkeypatch.setattr(urls, "is_ssh_session", lambda: True)
        monkeypatch.setattr(urls, "ssh_server_address", lambda: "box.example")
        _record(7811, held)

        services._doctor_remote_access_hint(7811)

        assert f"ssh -N {spec} box.example" in capsys.readouterr().out


class TestTheLinksFollowTheRecord:
    """Every sender of a login link reads the same record."""

    def test_kirocrew_token(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from kiro_crew import cli_server

        (home / "config.json").write_text(
            json.dumps({"timezone": "UTC", "dashboard": {"tailscale": {"enabled": False}}})
        )
        monkeypatch.setattr(cli_server, "tailnet_origin", lambda *_: None)
        monkeypatch.setattr(cli_server, "resolve_dashboard_host", lambda **_k: "localhost")
        monkeypatch.setattr(cli_server, "_probe_dashboard_health", lambda *_a, **_k: None)
        _record(5476, "127.0.0.1")

        cli_server._emit_session_urls(5476, SESSION)  # type: ignore[attr-defined]

        out = capsys.readouterr().out
        assert f"http://127.0.0.1:5476?token={SESSION}" in out
        assert "localhost:5476" not in out

    def test_kirocrew_token_with_both_families_held(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from kiro_crew import cli_server

        (home / "config.json").write_text(
            json.dumps({"timezone": "UTC", "dashboard": {"tailscale": {"enabled": False}}})
        )
        monkeypatch.setattr(cli_server, "tailnet_origin", lambda *_: None)
        monkeypatch.setattr(cli_server, "resolve_dashboard_host", lambda **_k: "localhost")
        monkeypatch.setattr(cli_server, "_probe_dashboard_health", lambda *_a, **_k: None)

        cli_server._emit_session_urls(5476, SESSION)  # type: ignore[attr-defined]

        assert f"http://localhost:5476?token={SESSION}" in capsys.readouterr().out

    def test_the_restart_banner(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        _floor_monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from kiro_crew import cli_server

        # Written before the POSIX switch below, which would send the writer's
        # chmod down a path a Windows interpreter does not have.
        _record(7777, "127.0.0.1")
        _floor_monkeypatch.setattr("kiro_crew.dashboard.urls.login_link_may_print", lambda: True)
        _floor_monkeypatch.setattr("kiro_crew.cli_server.platform_compat.IS_POSIX", True)
        monkeypatch.setattr(cli_server, "read_local_secret", lambda _port, **_kw: "test-secret")
        monkeypatch.setattr(
            cli_server.KiroCrewConfig, "load", lambda: MagicMock(dashboard=MagicMock(url=""))
        )
        monkeypatch.setattr(
            cli_server, "resolve_dashboard_host", lambda local_only=True: "localhost"
        )
        response = MagicMock()
        response.read.return_value = b'{"token": "abc123"}'
        response.__enter__ = lambda s: s
        response.__exit__ = MagicMock(return_value=False)

        with patch.object(cli_server, "_owner_verified_secret_urlopen", return_value=response):
            cli_server._print_token_url(7777)

        out = capsys.readouterr().out
        assert "http://127.0.0.1:7777?token=abc123" in out
        assert "localhost:7777?token=" not in out

    @staticmethod
    async def _chat_dm(dashboard_url: str) -> str:
        from kiro_crew.slack import allowlist

        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_DM")
        slack.post_message = AsyncMock(return_value=None)
        cfg = MagicMock()
        cfg.dashboard.url = dashboard_url
        cfg.slack.use_tunnel_url = False
        with (
            patch.object(allowlist.KiroCrewConfig, "load", return_value=cfg),
            patch.object(allowlist, "get_tunnel_url", return_value=""),
            patch.object(allowlist, "sel", return_value=MagicMock()),
            patch.object(allowlist, "devspaces_proxy_url", return_value=None),
        ):
            await allowlist.send_dashboard_link(slack, "U1")
        return str(slack.post_message.call_args[0][1])

    @pytest.mark.asyncio
    async def test_the_chat_dm_fallback_link(self, home: Path) -> None:
        _record(5476, "127.0.0.1")
        dm = await self._chat_dm("")
        assert "http://127.0.0.1:5476/?token=" in dm
        assert "localhost:5476" not in dm

    @pytest.mark.asyncio
    async def test_a_configured_dashboard_url_is_kept_in_the_dm(self, home: Path) -> None:
        _record(5476, "127.0.0.1")
        dm = await self._chat_dm("http://localhost:5476")
        assert "http://localhost:5476/?token=" in dm

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("configured_host", "link_host"),
        [
            pytest.param(None, "127.0.0.1", id="default-host"),
            pytest.param("localhost", "localhost", id="configured-host"),
        ],
    )
    async def test_the_startup_link_and_auto_open(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        configured_host: str | None,
        link_host: str,
    ) -> None:
        # The boot path the terminal-only test drives, with a record for the port:
        # with the default host both printed lines and the opened page name the
        # held literal; a configured host is printed as configured.
        orch = _make_orchestrator(no_dashboard=False, no_open=False)
        for name in (
            "_init_services",
            "_start_embeddings",
            "_auto_migrate_memory",
            "_init_cron",
            "_init_heartbeat",
            "_init_autonudge",
            "_check_for_updates",
            "_shutdown",
        ):
            setattr(orch, name, AsyncMock())
        for name in ("_init_mcp_discovery", "_init_subagents", "_init_task_runner"):
            setattr(orch, name, MagicMock())
        orch.sessions = MagicMock()
        orch.sessions.start_pool = AsyncMock()

        async def _init_dash() -> None:
            orch._local_only = True
            orch._configured_host = configured_host
            orch._dashboard_port = 6779

        orch._init_dashboard = _init_dash
        real_open, opened = orch._auto_open_dashboard, asyncio.Event()

        async def _open(*args: object, **kwargs: object) -> None:
            await real_open(*args, **kwargs)
            opened.set()

        orch._auto_open_dashboard = _open
        monkeypatch.delenv("SSH_CONNECTION", raising=False)
        monkeypatch.delenv("SSH_CLIENT", raising=False)
        _record(6779, "127.0.0.1")
        stdout = io.StringIO()
        fresh_event = stop_after_boot(orch)
        loop = asyncio.get_running_loop()
        with ExitStack() as stack:
            stack.enter_context(patch.object(loop, "add_signal_handler"))
            stack.enter_context(patch("kiro_crew.shutdown_event", fresh_event))
            stack.enter_context(patch("kiro_crew.slack.gateway.shutdown_event", fresh_event))
            stack.enter_context(
                patch(
                    "kiro_crew.dashboard.start_announcement.resolve_dashboard_host",
                    return_value="localhost",
                )
            )
            stack.enter_context(
                patch("kiro_crew.dashboard.urls.machine_hostname", return_value="localhost")
            )
            stack.enter_context(
                patch("kiro_crew.dashboard.urls.is_ssm_session", return_value=False)
            )
            stack.enter_context(
                patch("kiro_crew.dashboard.urls.devspaces_proxy_url", return_value=None)
            )
            stack.enter_context(patch("kiro_crew.slack.events.init_socket_mode"))
            stack.enter_context(patch("kiro_crew.slack.interactions.init"))
            stack.enter_context(patch("kiro_crew.slack.events.SeenCache"))
            stack.enter_context(patch("kiro_crew.session.cleanup_orphaned_sessions"))
            stack.enter_context(
                patch("kiro_crew.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock)
            )
            stack.enter_context(patch("os._exit"))
            stack.enter_context(
                patch("kiro_crew.slack.gateway.platform_compat.raise_nofile_soft_limit")
            )
            stack.enter_context(patch.object(stdout, "isatty", return_value=True))
            stack.enter_context(patch("sys.stdout", stdout))
            browser = stack.enter_context(
                patch(
                    "kiro_crew.platform_compat.browser_open_with_user_lookup",
                    side_effect=TimeoutError,
                )
            )
            stack.enter_context(
                patch("kiro_crew.slack.gateway.subprocess_executor", return_value=None)
            )
            stack.enter_context(
                patch(
                    "kiro_crew.dashboard.start_announcement.subprocess_executor", return_value=None
                )
            )
            await finished(orch.run(), "the gateway boot")
            await await_until(opened, what="the browser auto-open")

        printed = stdout.getvalue()
        assert printed.count(f"   http://{link_host}:6779?token=") == 2, printed
        assert browser.call_args.args[1].startswith(f"http://{link_host}:6779?token=")


class TestTheHeldLiteralIsServedWhereItWasSent:
    """The canonical-host redirect does not send a held-literal page back to the name."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "query",
        [pytest.param({}, id="signed-in-page"), pytest.param({"token": "DUMMY"}, id="login-link")],
    )
    async def test_a_degraded_gateway_serves_the_literal_page(self, query: dict[str, str]) -> None:
        from aiohttp.test_utils import TestClient, TestServer

        # Only the primary is recorded: the second family was refused.
        state = SimpleNamespace(_listener_sidecars={"primary": (7777, "127.0.0.1", "s")})

        async def _ok(_request: web.Request) -> web.Response:
            return web.Response(text="served here")

        redirect = dashboard_server.build_host_canonical_redirect(
            "localhost",
            holds_every_family=lambda: dashboard_server._holds_every_loopback_family(state),
        )
        app = web.Application(middlewares=[redirect])
        app.router.add_get("/", _ok)

        async with TestClient(TestServer(app)) as client:
            resp = await client.get(
                "/",
                params=query,
                headers={"Host": "127.0.0.1:7777", "Sec-Fetch-Dest": "document"},
                allow_redirects=False,
            )
            assert resp.status == 200
            assert await resp.text() == "served here"
            assert "Location" not in resp.headers
