"""``kirocrew stop`` / ``kirocrew restart`` without ``--port`` ask the held-off check first.

A systemd ``stop`` / ``restart`` and a launchd bootout / ``kickstart -k`` end the gateway
without asking it, so the ask (``_refuse_if_held_off``) runs before the service manager
is handed the command, and once: no later path asks again (#52327). The real
``service_controller`` dispatch runs, with only the platform verbs replaced, so each
case holds for both service managers.
"""

import contextlib
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest
from cli_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _doctor_reads_the_warm_probe_cache,
)

from kiro_crew.service.common import Platform, RestartReport, ScopeRestart

PORT = 5476
WHEN_IDLE = f"http://127.0.0.1:{PORT}/api/restart/when-idle"
SHUTDOWN = f"http://127.0.0.1:{PORT}/api/shutdown"
SERVICES = [Platform.SYSTEMD, Platform.LAUNCHD]
SERVICE_IDS = ["systemd", "launchd"]
NOT_HELD_OFF = [
    {"idle": True, "turns": 0, "background": 0},
    {"idle": False, "turns": 1, "background": 0, "held_off": "some_future_code"},
    urllib.error.URLError(ConnectionRefusedError("refused")),
]
NOT_HELD_OFF_IDS = ["nothing-held-off", "unknown-code", "gateway-down"]


def _held(code):
    return {"idle": True, "turns": 0, "background": 0, "held_off": code}


@pytest.fixture
def gateway():
    """The gateway's answers by URL, and the URLs the CLI asked, in order."""
    answers: dict = {}
    asked: list[str] = []

    def send(req, port, timeout, *, operation):
        asked.append(req.full_url)
        answer = answers[req.full_url]
        if isinstance(answer, BaseException):
            raise answer
        context = MagicMock()
        response = context.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps(answer).encode()
        return context

    with (
        patch("kiro_crew.cli_server.read_local_secret", return_value="s3cret"),
        patch("kiro_crew.cli_server._owner_verified_secret_urlopen", send),
        patch("kiro_crew.cli_server.resolve_client_port", return_value=PORT),
        patch("kiro_crew.cli_server._recorded_gateway_pid", return_value=1234),
    ):
        yield answers, asked


@pytest.fixture
def service():
    """Pin the platform to a service manager and replace its verbs; every verb is a mock."""
    from kiro_crew.service import controller

    @contextlib.contextmanager
    def pinned(plat, *, running=True):
        with (
            patch.object(controller, "current_platform", return_value=plat),
            patch.object(controller.linux, "is_active", return_value=running),
            patch.object(controller.linux, "stop", return_value=[]) as linux_stop,
            patch.object(
                controller.linux,
                "restart",
                return_value=RestartReport((ScopeRestart("system", True),)),
            ) as linux_restart,
            patch.object(controller.macos, "stop", return_value=running) as macos_stop,
            patch.object(controller.macos, "is_loaded", return_value=running),
            patch.object(controller.macos, "restart", return_value=True) as macos_restart,
            patch.object(controller, "_repair_dead_launchd_launcher"),
            patch.object(controller, "restarted_headless", return_value=True),
        ):
            yield {
                "stop": linux_stop if plat == Platform.SYSTEMD else macos_stop,
                "restart": linux_restart if plat == Platform.SYSTEMD else macos_restart,
            }

    return pinned


@pytest.fixture
def mock_sel():
    mock = MagicMock()
    with patch("kiro_crew.cli_server.sel", return_value=mock):
        yield mock


@pytest.fixture(autouse=True)
def _quiet_side_effects():
    with (
        patch("kiro_crew.cli_server._stop_mcp_gateway_daemon"),
        patch("kiro_crew.cli_server._refuse_if_gateway_outlived_service_stop"),
        patch("kiro_crew.cli_server._print_running_cron_runs"),
        patch("kiro_crew.cli_server._print_token_url"),
        patch("kiro_crew.cli_server._print_resume_hint"),
        patch("kiro_crew.dashboard.headless.print_client_access"),
        patch("kiro_crew.cli_server.service_controller.service_alias_holder", return_value=None),
    ):
        yield


def _audit(mock_sel):
    return [
        (c.kwargs["outcome"], c.kwargs["resources"]) for c in mock_sel.log_api_access.mock_calls
    ]


def _refusal(code):
    work = "a worktree removal" if code == "removal_in_progress" else "a cutover"
    return (
        f"❌ Not stopping the gateway on port {PORT}: {work} is in progress. "
        "Try again once it has finished."
    )


@pytest.mark.parametrize("plat", SERVICES, ids=SERVICE_IDS)
@pytest.mark.parametrize("code", ["removal_in_progress", "cutover_in_progress"])
def test_a_service_stop_is_held_off(gateway, service, mock_sel, capsys, plat, code):
    from kiro_crew.cli_server import EXIT_HELD_OFF, _stop

    answers, asked = gateway
    answers[WHEN_IDLE] = _held(code)
    with service(plat) as verbs, pytest.raises(SystemExit) as exc:
        _stop(None)
    assert exc.value.code == EXIT_HELD_OFF
    verbs["stop"].assert_not_called()
    assert asked == [WHEN_IDLE]
    assert _audit(mock_sel) == [("denied", f"port={PORT} reason={code}")]
    assert _refusal(code) in capsys.readouterr().out


@pytest.mark.parametrize("plat", SERVICES, ids=SERVICE_IDS)
@pytest.mark.parametrize("answer", NOT_HELD_OFF, ids=NOT_HELD_OFF_IDS)
def test_a_service_stop_not_held_off_goes_to_the_service_manager(
    gateway, service, mock_sel, capsys, plat, answer
):
    from kiro_crew.cli_server import _stop

    answers, asked = gateway
    answers[WHEN_IDLE] = answer
    with service(plat) as verbs:
        _stop(None)
    verbs["stop"].assert_called_once()
    assert asked == [WHEN_IDLE]
    assert _audit(mock_sel) == [("allowed", f"port={PORT} via=service")]
    assert "✅ Stopped kirocrew service." in capsys.readouterr().out


@pytest.mark.parametrize("plat", SERVICES, ids=SERVICE_IDS)
def test_a_service_stop_without_a_secret_asks_nothing_and_stops(gateway, service, plat):
    from kiro_crew.cli_server import _stop

    _answers, asked = gateway
    with (
        patch("kiro_crew.cli_server.read_local_secret", return_value=None),
        service(plat) as verbs,
    ):
        _stop(None)
    verbs["stop"].assert_called_once()
    assert asked == []


def test_a_stop_with_no_service_and_no_listener_asks_once(gateway, service, mock_sel):
    """No service ran, so the stop falls through to the authenticated shutdown, which
    does not ask a second time."""
    from kiro_crew.cli_server import _stop

    answers, asked = gateway
    answers[WHEN_IDLE] = {"idle": True, "turns": 0, "background": 0}
    answers[SHUTDOWN] = {"ok": True, "shutting_down": True}
    with (
        service(Platform.SYSTEMD, running=False) as verbs,
        patch("kiro_crew.cli_server.platform_compat.find_listening_pids", return_value=[]),
        patch("kiro_crew.cli_server._refuse_desktop_supervised", return_value=False),
    ):
        _stop(None)
    verbs["stop"].assert_not_called()
    assert asked == [WHEN_IDLE, SHUTDOWN]


def test_a_stop_with_no_service_and_a_gateway_listener_asks_once(gateway, service):
    """The SIGTERM path does not ask again either."""
    from kiro_crew.cli_server import _stop

    answers, asked = gateway
    answers[WHEN_IDLE] = {"idle": True, "turns": 0, "background": 0}
    with (
        service(Platform.LAUNCHD, running=False),
        patch("kiro_crew.cli_server.platform_compat.find_listening_pids", return_value=[1234]),
        patch(
            "kiro_crew.cli_server.platform_compat.process_command_line",
            return_value="python3 -m kiro_crew gateway",
        ),
        patch("kiro_crew.cli_server.platform_compat.IS_WINDOWS", False),
        patch("kiro_crew.cli_server.platform_compat.pid_exists", return_value=False),
        patch("kiro_crew.cli_server._refuse_desktop_supervised", return_value=False),
        patch("os.kill") as mock_kill,
    ):
        _stop(None)
    mock_kill.assert_called_once()
    assert asked == [WHEN_IDLE]


@pytest.mark.parametrize("plat", SERVICES, ids=SERVICE_IDS)
@pytest.mark.parametrize("code", ["removal_in_progress", "cutover_in_progress"])
def test_a_service_restart_is_held_off(gateway, service, mock_sel, capsys, plat, code):
    from kiro_crew.cli_server import EXIT_HELD_OFF, _restart

    answers, asked = gateway
    answers[WHEN_IDLE] = _held(code)
    with service(plat) as verbs, pytest.raises(SystemExit) as exc:
        _restart(None)
    assert exc.value.code == EXIT_HELD_OFF
    verbs["restart"].assert_not_called()
    assert asked == [WHEN_IDLE]
    assert _audit(mock_sel) == [("denied", f"port={PORT} reason={code}")]
    assert _refusal(code) in capsys.readouterr().out


@pytest.mark.parametrize("plat", SERVICES, ids=SERVICE_IDS)
@pytest.mark.parametrize("answer", NOT_HELD_OFF, ids=NOT_HELD_OFF_IDS)
def test_a_service_restart_not_held_off_goes_to_the_service_manager(
    gateway, service, mock_sel, capsys, plat, answer
):
    from kiro_crew.cli_server import _restart

    answers, asked = gateway
    answers[WHEN_IDLE] = answer
    with service(plat) as verbs:
        _restart(None)
    verbs["restart"].assert_called_once()
    assert asked == [WHEN_IDLE]
    assert _audit(mock_sel) == [("allowed", f"port={PORT} via=service")]
    assert "✅ Restarted kirocrew service." in capsys.readouterr().out


def test_a_restart_with_no_service_still_reaches_the_foreground_stop(gateway, service):
    """Nothing held off and no service ran: the restart goes on to ``_stop`` as before,
    which asks again right before it ends the gateway."""
    from kiro_crew.cli_server import _restart

    answers, asked = gateway
    answers[WHEN_IDLE] = {"idle": True, "turns": 0, "background": 0}
    with (
        service(Platform.SYSTEMD, running=False) as verbs,
        patch("kiro_crew.cli_server.service_controller.installed_unit_path", return_value=None),
        patch("kiro_crew.cli_server._refuse_desktop_supervised", return_value=False),
        patch("kiro_crew.cli_restart_headless.live_gateway_headless", return_value=False),
        patch("kiro_crew.cli_restart_in_place.restart_in_place", return_value=False),
        patch("kiro_crew.cli_server.platform_compat.find_listening_pids", return_value=[1234]),
        patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
        patch("kiro_crew.cli_server._stop") as mock_stop,
        patch("kiro_crew.cli_server._wait_for_pids_exit", return_value=[]),
        patch("kiro_crew.cli_server._spawn_detached_gateway", return_value=MagicMock(pid=99)),
        patch("kiro_crew.cli_server._RESTART_TOKEN_WAIT", 0),
        patch("kiro_crew.cli_server._wait_gateway_ready") as mock_ready,
    ):
        from kiro_crew import cli_server

        mock_ready.return_value = (cli_server._READY_OK, None)
        _restart(None)
    verbs["restart"].assert_not_called()
    mock_stop.assert_called_once_with(None)
    assert asked == [WHEN_IDLE]


@pytest.mark.parametrize("verb", ["stop", "restart"])
def test_an_explicit_port_does_not_ask_before_the_service(gateway, service, verb):
    """``--port`` never reaches the service manager, so the up-front ask is not made:
    the path it takes asks for itself, as before."""
    from kiro_crew import cli_server

    with (
        service(Platform.SYSTEMD) as verbs,
        patch("kiro_crew.cli_server._refuse_if_held_off") as mock_ask,
        patch("kiro_crew.cli_server.platform_compat.find_listening_pids", return_value=[]),
        patch("kiro_crew.cli_server._report_authenticated_shutdown", return_value=False),
        patch("kiro_crew.cli_server._refuse_desktop_supervised", return_value=False),
        patch("kiro_crew.cli_server._stop") if verb == "restart" else contextlib.nullcontext(),
        patch("kiro_crew.cli_restart_headless.live_gateway_headless", return_value=False),
        patch("kiro_crew.cli_restart_in_place.restart_in_place", return_value=True),
        contextlib.suppress(SystemExit),
    ):
        getattr(cli_server, f"_{verb}")(PORT)
    verbs[verb].assert_not_called()
    mock_ask.assert_not_called()
