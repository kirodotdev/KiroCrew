"""LTS boot exits before the bind when the kiro sign-in or the policy fails.

Design: docs/request-for-change/rfc-crew-lts-edition.md, "LTS gate" and
D4: the start check reads the one LTS sign-in (vault first, else kiro-cli's
own sign-in), never ``kiro-cli whoami``. The resolver itself is covered in
``test_lts_sign_in.py``.
"""

from __future__ import annotations

import socket
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from kiro_crew import lts_boot
from kiro_crew.dashboard import lts_gate_middleware as gate_mw
from kiro_crew.kiro_prerequisite import PrerequisiteStatus, ProcessResult
from kiro_crew.platform.context import PlatformCompositionError


@pytest.fixture
def lts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")


@pytest.fixture
def tcp_listens(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every TCP socket that starts listening while the test runs."""
    seen: list[Any] = []
    real_listen = socket.socket.listen

    def listen(self: socket.socket, *args: Any) -> None:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            seen.append(self.getsockname())
        real_listen(self, *args)

    monkeypatch.setattr(socket.socket, "listen", listen)
    return seen


class FakeService:
    """A ``KiroPrerequisiteService`` whose boot probe answers what the test sets."""

    instances: list[FakeService] = []
    status = PrerequisiteStatus(platform="linux")

    def __init__(self, **_kwargs: Any) -> None:
        self.boot_probes = 0
        FakeService.instances.append(self)

    @property
    def authenticated(self) -> bool:
        return bool(self.boot_probes) and FakeService.status.authenticated

    async def boot_login_status(self) -> PrerequisiteStatus:
        self.boot_probes += 1
        return FakeService.status


@pytest.fixture
def fake_service(monkeypatch: pytest.MonkeyPatch) -> type[FakeService]:
    FakeService.instances = []
    FakeService.status = PrerequisiteStatus(platform="linux", installed=True)
    monkeypatch.setattr("kiro_crew.kiro_prerequisite.KiroPrerequisiteService", FakeService)
    return FakeService


def _set(fake: type[FakeService], **fields: Any) -> None:
    fake.status = replace(fake.status, **fields)


@pytest.fixture
def vault_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew.auth.store import TokenStore

    store = TokenStore(tmp_path / "vault")
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: store)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    return store


@pytest.fixture
def empty_vault(vault_store: Any) -> None:
    """No sign-in anywhere: an empty vault, and the floor hides kiro-cli's store."""


@pytest.fixture
def vault_signed_in(vault_store: Any) -> None:
    from datetime import datetime, timedelta, timezone

    from kiro_crew.auth.store import KasToken

    vault_store.save(
        KasToken(
            access_token="fake-access",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Enterprise",
            identity="identity_center",
            profile_arn="arn:aws:codewhisperer:us-east-1:123456789012:profile/ABCDEFGHIJKL",
            auth_method="identity_center",
        )
    )


# The login check: the one LTS sign-in (RFC D4), not kiro-cli whoami


@pytest.mark.asyncio
async def test_no_sign_in_exits_naming_the_sign_in(
    lts: None,
    empty_vault: None,
    fake_service: type[FakeService],
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        await lts_boot.require_kiro_login()
    assert exc.value.code == lts_boot.EXIT_CODE != 0
    err = capsys.readouterr().err
    assert "no Kiro sign-in was found" in err
    assert lts_boot.sign_in.vault_sign_in_command() in err
    # kiro-cli whoami is not the LTS gate.
    assert fake_service.instances == []


@pytest.mark.asyncio
async def test_a_vault_sign_in_boots(
    lts: None, vault_signed_in: None, fake_service: type[FakeService]
) -> None:
    assert await lts_boot.require_kiro_login() is None
    assert fake_service.instances == []


@pytest.mark.asyncio
async def test_a_resolver_that_raises_exits(
    lts: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> None:
        raise OSError("boom")

    monkeypatch.setattr(lts_boot.sign_in, "resolve", broken)
    with pytest.raises(SystemExit) as exc:
        await lts_boot.require_kiro_login()
    assert exc.value.code == lts_boot.EXIT_CODE
    assert "could not be checked (OSError)" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_no_sign_in_exits_with_no_companion_installed(
    lts: None,
    empty_vault: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The login gate keys off the build's edition, not a companion.
    monkeypatch.setattr("kiro_crew.platform.discovery.plugin_entry_points", lambda: [])
    with pytest.raises(SystemExit) as exc:
        await lts_boot.require_kiro_login()
    assert exc.value.code == lts_boot.EXIT_CODE
    assert "no Kiro sign-in was found" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("cause", "needle"),
    [
        ("no_sign_in", "kas login --provider idc"),
        ("sign_in_unusable", "Sign in again"),
        ("unreachable", "can reach the governance service"),
        ("refused", "as an account of your organisation"),
        ("not_eligible", "Identity Center"),
        ("account_changed", "changed while Kiro Crew was running"),
        ("bad_rules", "Ask your administrator"),
    ],
)
def test_a_failed_policy_names_the_fix_for_its_cause(
    lts: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cause: str,
    needle: str,
) -> None:
    from kiro_crew.platform import enterprise_policy_fetch as epf

    monkeypatch.setattr(epf, "_last_failure", (cause, "the recorded failure"))
    with pytest.raises(SystemExit):
        lts_boot.refuse_policy_boot(PlatformCompositionError("no ceiling (the recorded failure)"))
    err = capsys.readouterr().err
    assert needle in err
    assert err.count("\n") == 2  # one failed line, one fix line


def test_an_earlier_failures_cause_is_not_reused(
    lts: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A fetch that failed as unreachable and was recovered by the cache must not lend
    # its fix sentence to a later, unrelated composition failure.
    from kiro_crew.platform import enterprise_policy_fetch as epf

    monkeypatch.setattr(epf, "_last_failure", ("unreachable", "could not be reached"))
    with pytest.raises(SystemExit):
        lts_boot.refuse_policy_boot(PlatformCompositionError("companion mismatch"))
    err = capsys.readouterr().err
    assert "can reach the governance service and that you are signed in" in err
    assert "Check that this machine can reach the governance service, then" not in err


def _real_service(tmp_path: Path, whoami: ProcessResult) -> tuple[Any, list[list[str]]]:
    from kiro_prerequisite_helpers import _make_executable, _no_audit

    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

    executable = tmp_path / ".local" / "bin" / "kiro-cli"
    _make_executable(executable)
    calls: list[list[str]] = []

    async def run(_command: str, args: list[str], **_kwargs: Any) -> ProcessResult:
        calls.append(args)
        if args == ["--version"]:
            return ProcessResult(ok=True)
        if args == ["whoami"]:
            return whoami
        return ProcessResult(ok=False)

    service = KiroPrerequisiteService(
        platform_name="linux",
        environ={"HOME": str(tmp_path), "PATH": f"{executable.parent}:/usr/bin:/bin"},
        home=tmp_path,
        process_runner=run,
        audit_writer=_no_audit,
    )
    return service, calls


@pytest.mark.asyncio
async def test_the_boot_probe_runs_only_version_and_whoami(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The spec and acp checks wait for the post-bind probe, which still runs
    # them: the boot probe leaves the probe not done. A host with a Kiro CLI
    # role, so the installed kiro-cli is one a session spawns.
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite_probe._kiro_cli_outside_installation", lambda: False
    )
    service, calls = _real_service(tmp_path, ProcessResult(ok=True))
    status = await service.boot_login_status()
    assert status.authenticated is True and status.ready is False
    assert calls == [["--version"], ["whoami"]]
    assert service.authenticated
    await service.snapshot()
    assert ["acp", "--help"] in calls[2:]


@pytest.mark.asyncio
async def test_the_post_bind_probe_spawns_no_kiro_cli_nothing_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KAS runs Kiro Crew's own engine: on a host where no role runs kiro-cli,
    neither the first-run boot probe nor the post-bind probe spawns kiro-cli."""
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite_probe._kiro_cli_outside_installation", lambda: True
    )
    service, calls = _real_service(tmp_path, ProcessResult(ok=True))
    await service.boot_login_status()
    assert calls == []
    await service.snapshot()
    assert calls == []


@pytest.mark.asyncio
async def test_a_whoami_timeout_carries_its_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A host where something still runs kiro-cli, so the boot probe reads it.
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite_probe._kiro_cli_outside_installation", lambda: False
    )
    service, _calls = _real_service(tmp_path, ProcessResult(ok=False, timed_out=True))
    status = await service.boot_login_status()
    assert status.authenticated is False
    assert "whoami timed out" in status.probe_error


@pytest.mark.asyncio
async def test_oss_checks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite.KiroPrerequisiteService",
        MagicMock(side_effect=AssertionError("oss must not probe at boot")),
    )
    assert await lts_boot.require_kiro_login() is None


# The gate starts open on the verified login, and refuses a caller that skipped it


def test_gate_starts_open_after_the_boot_check(lts: None, fake_service: type[FakeService]) -> None:
    _set(fake_service, authenticated=True)
    service = FakeService()
    service.boot_probes = 1
    app = web.Application()
    gate_mw.install_lts_gate(app, service)  # type: ignore[arg-type]
    assert app[gate_mw.GATE_APP_KEY].is_open
    assert not gate_mw.login_screen_required(app)


def test_gate_reads_the_one_sign_in_by_default(lts: None, vault_signed_in: None) -> None:
    app = web.Application()
    gate_mw.install_lts_gate(app)
    assert app[gate_mw.GATE_APP_KEY].is_open


def test_gate_with_no_sign_in_refuses_to_install(lts: None, empty_vault: None) -> None:
    app = web.Application()
    with pytest.raises(RuntimeError, match="boot login check"):
        gate_mw.install_lts_gate(app)


def test_gate_refuses_to_install_without_a_login(lts: None) -> None:
    app = web.Application()
    with pytest.raises(RuntimeError, match="boot login check"):
        gate_mw.install_lts_gate(app, SimpleNamespace(authenticated=False))  # type: ignore[arg-type]
    assert gate_mw.GATE_APP_KEY not in app


# The gateway: the check runs before any service and the port is never opened


def _bare_orchestrator(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    from kiro_crew import session
    from kiro_crew.metrics import sessions as session_metrics
    from kiro_crew.slack import gateway
    from kiro_crew.slack.gateway import GatewayOrchestrator

    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch._background_tasks = set()
    orch._test_mode = True
    orch._no_dashboard = False
    orch._headless = False
    orch._listener = None
    for method in (
        "_init_services",
        "_start_embeddings",
        "_init_mcp_gateway",
        "_init_cron",
        "_init_dashboard",
        "_init_api_server",
    ):
        monkeypatch.setattr(orch, method, AsyncMock())
    monkeypatch.setattr(gateway.crash_guard, "install_loop_handler", MagicMock())
    monkeypatch.setattr(gateway.platform_compat, "raise_nofile_soft_limit", MagicMock())
    monkeypatch.setattr(gateway.platform_compat, "probe_file_persistence", lambda home: None)
    monkeypatch.setattr(gateway, "data_home", lambda: tmp_path)
    monkeypatch.setattr(gateway, "warm_backend", MagicMock())
    monkeypatch.setattr(session, "cleanup_orphaned_sessions", MagicMock())
    monkeypatch.setattr(session_metrics, "backfill_crashed_sessions", lambda cutoff: 0)
    return orch


@pytest.mark.asyncio
async def test_gateway_without_a_login_exits_before_any_service_or_bind(
    lts: None,
    empty_vault: None,
    fake_service: type[FakeService],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    tcp_listens: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    orch = _bare_orchestrator(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as exc:
        await orch.run()
    assert exc.value.code == lts_boot.EXIT_CODE
    assert "no Kiro sign-in was found" in capsys.readouterr().err
    for method in ("_init_services", "_init_mcp_gateway", "_init_dashboard", "_init_api_server"):
        getattr(orch, method).assert_not_awaited()
    assert tcp_listens == []


@pytest.mark.asyncio
async def test_oss_gateway_boots_on_without_a_login_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    class ReachedServices(Exception):
        pass

    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite.KiroPrerequisiteService",
        MagicMock(side_effect=AssertionError("oss must not probe at boot")),
    )
    orch = _bare_orchestrator(monkeypatch, tmp_path)
    monkeypatch.setattr(orch, "_init_services", AsyncMock(side_effect=ReachedServices))
    from kiro_crew.slack import gateway

    monkeypatch.setattr(gateway.cautious_boot, "initialize", AsyncMock())
    with pytest.raises(ReachedServices):
        await orch.run()
    assert orch._boot_kiro_service is None


@pytest.mark.asyncio
async def test_api_server_without_a_login_exits_before_the_bind(
    lts: None,
    empty_vault: None,
    fake_service: type[FakeService],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    tcp_listens: list[Any],
) -> None:
    # A caller that hands in no verified service gets the same check, still
    # before the TCP site starts.
    import kiro_crew.config.loader as _loader
    import kiro_crew.dashboard.server as _srv
    import kiro_crew.dashboard.state as _st

    monkeypatch.setattr(_st, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(_srv, "data_home", lambda: tmp_path)
    monkeypatch.setattr(_loader, "config_dir", lambda: tmp_path)
    site_start = AsyncMock()
    monkeypatch.setattr(web.SockSite, "start", site_start)

    from kiro_crew.dashboard.server import start_api_server

    with pytest.raises(SystemExit) as exc:
        await start_api_server(sessions=MagicMock(), crons=MagicMock(), lessons=MagicMock(), port=0)
    assert exc.value.code == lts_boot.EXIT_CODE
    site_start.assert_not_awaited()
    assert tcp_listens == []


# The governance policy


def test_failed_policy_exits_with_the_fix(lts: None, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        lts_boot.refuse_policy_boot(PlatformCompositionError("central policy unreachable"))
    assert exc.value.code == lts_boot.EXIT_CODE
    err = capsys.readouterr().err
    assert "governance rules" in err and "central policy unreachable" in err
    assert "start Kiro Crew again" in err


def test_oss_policy_failure_is_left_to_the_caller(capsys: pytest.CaptureFixture[str]) -> None:
    # Returns, so the caller re-raises exactly as before this change.
    assert lts_boot.refuse_policy_boot(PlatformCompositionError("x")) is None
    assert capsys.readouterr().err == ""


def test_lts_non_composition_error_is_left_to_the_caller(
    lts: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lts_boot.refuse_policy_boot(ValueError("x")) is None
    assert capsys.readouterr().err == ""


@pytest.mark.asyncio
async def test_run_gateway_with_a_failed_policy_exits_before_the_orchestrator(
    lts: None,
    monkeypatch: pytest.MonkeyPatch,
    tcp_listens: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # run_gateway runs on the facade's globals, so the patch surface is the facade.
    from kiro_crew.slack import gateway

    def failed_policy(_cfg: Any) -> None:
        raise PlatformCompositionError("central policy unreachable")

    monkeypatch.setattr(gateway, "boot_platform", failed_policy)
    monkeypatch.setattr(gateway, "set_publish_disabled", MagicMock())
    monkeypatch.setattr(
        gateway, "GatewayOrchestrator", MagicMock(side_effect=AssertionError("must not construct"))
    )
    with pytest.raises(SystemExit) as exc:
        await gateway.run_gateway(MagicMock(), test_mode=True)
    assert exc.value.code == lts_boot.EXIT_CODE
    assert "central policy unreachable" in capsys.readouterr().err
    assert tcp_listens == []


def test_cli_with_a_failed_policy_exits_before_the_gateway(
    lts: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    tcp_listens: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kiro_crew import cli, cli_server

    def failed_policy(_cfg: Any) -> None:
        raise PlatformCompositionError("central policy unreachable")

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "boot_platform", failed_policy)
    # Signed in, so the failure is the rules, not the sign-in: it exits as before
    # (the signed-out start is test_lts_signin_gateway.py).
    monkeypatch.setattr("kiro_crew.lts_signin_gateway.signed_in", lambda: True)
    monkeypatch.setattr(cli, "maybe_reexec", lambda _argv: None)
    # Process-wide side effects of a real gateway start that this test skips.
    monkeypatch.setattr(
        cli.platform_compat, "limit_malloc_arenas", cli.platform_compat.MallocArenaCap
    )
    monkeypatch.setattr(cli, "_setup_cli_logging", lambda *_args: None)
    monkeypatch.setattr(
        cli_server, "_gateway", MagicMock(side_effect=AssertionError("must not start"))
    )
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "gateway", "--test-mode", "--no-open"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == lts_boot.EXIT_CODE
    assert "central policy unreachable" in capsys.readouterr().err
    assert tcp_listens == []


@pytest.mark.asyncio
async def test_a_clear_signed_out_whoami_reads_as_no_sign_in(tmp_path: Path) -> None:
    from kiro_crew.kiro_prerequisite import _WHOAMI_SIGNED_OUT_MARKER

    signed_out = ProcessResult(ok=False, returncode=1, output=_WHOAMI_SIGNED_OUT_MARKER)
    service, _calls = _real_service(tmp_path, signed_out)
    status = await service.boot_login_status()
    assert status.authenticated is False and status.probe_error == ""
