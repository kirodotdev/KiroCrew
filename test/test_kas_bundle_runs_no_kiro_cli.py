"""Where nothing runs kiro-cli (KAS on Crew's own engine), no reader spawns it.

``crewmate_harness.kiro_cli_outside_installation`` is the one rule: the default
harness is KAS (whatever a saved ``agent.kas_bundle`` says) and no other configured
choice or open chat runs kiro-cli. Each reader that would spawn an installed kiro-cli to
describe the installation is driven here with a kiro-cli present and its spawn
recorded: the readiness probe, its Update action, ``kirocrew doctor``'s sign-in
row, the diagnostics bundle's version line, the sign-in card's account name and the
registry marker's account type. Config is written to the per-test data home, not
patched, so each test also runs against the real rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kiro_prerequisite_helpers import _agents_dir_never_the_real_home  # noqa: F401
from kiro_prerequisite_helpers import _isolate_agent_specs  # noqa: F401
from kiro_prerequisite_helpers import _make_executable, _no_audit

from kiro_crew.agent_sdk import backends as registry
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService, ProcessResult

_BUNDLE = {"acp_backend": "kas", "kas_bundle": True}


def _write_config(agent: dict[str, Any], agents: dict[str, Any] | None = None) -> None:
    from kiro_crew.config.loader import KiroCrewConfig, config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc: dict[str, Any] = {"agent": agent}
    if agents:
        doc["agents"] = agents
    path.write_text(json.dumps(doc), encoding="utf-8")
    KiroCrewConfig.load()


@pytest.fixture(name="bundle")
def bundle_fixture() -> None:
    _write_config(_BUNDLE)


@pytest.fixture(autouse=True)
def _no_session_picks(_floor_monkeypatch):
    from kiro_crew.members_parts import member_sessions

    _floor_monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})


# ── the rule ────────────────────────────────────────────────────────────────


def _cfg(agent: dict[str, Any], pins: dict[str, str] | None = None) -> SimpleNamespace:
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.config.loader_builders import _build_agent_config

    agents = {
        name: KiroCrewAgentConfig(
            member_id=f"{name}-0123456789ab", kiro_agent=name, acp_backend=pin
        )
        for name, pin in (pins or {}).items()
    }
    return SimpleNamespace(agent=_build_agent_config(agent), agents=agents)


@pytest.mark.parametrize(
    ("agent", "pins", "expected"),
    [
        (_BUNDLE, None, True),
        # A saved ``kas_bundle`` is ignored: every KAS spawn runs Crew's own engine.
        ({"acp_backend": "kas"}, None, True),
        ({"acp_backend": "kas", "kas_bundle": False}, None, True),
        # Another main harness runs no kiro-cli either, beside KAS crewmates or not.
        ({"acp_backend": "claude", "kas_bundle": True}, None, True),
        ({"acp_backend": "claude", "member_acp_backend": "kas"}, None, True),
        # A stored "kiro" runs on KAS, as a Bot pin or a failover member does.
        ({"acp_backend": "kiro", "kas_bundle": True}, None, True),
        (_BUNDLE, {"nova": "kiro"}, True),
        ({**_BUNDLE, "acp_failover": {"enabled": True, "chain": ["kiro"]}}, None, True),
        (_BUNDLE, {"nova": "kas"}, True),
    ],
)
def test_the_rule(_floor_monkeypatch, agent, pins, expected) -> None:
    from kiro_crew.crewmate_harness import kiro_cli_outside_installation

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    assert kiro_cli_outside_installation(_cfg(agent, pins)) is expected


def test_a_chat_created_with_a_kiro_pick_runs_no_kiro_cli(_floor_monkeypatch) -> None:
    from kiro_crew.crewmate_harness import kiro_cli_outside_installation
    from kiro_crew.members_parts import member_sessions

    _floor_monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {"web:a": "kiro"})
    assert kiro_cli_outside_installation(_cfg(_BUNDLE)) is True


def test_a_kiro_cli_session_this_process_started_keeps_the_readers() -> None:
    """A chat that inherited a Kiro CLI default records no pick, but its process
    still runs kiro-cli after the default moves to KAS."""
    from kiro_crew.crewmate_harness import (
        kiro_cli_outside_installation,
        note_kiro_cli_session_started,
    )

    assert kiro_cli_outside_installation(_cfg(_BUNDLE)) is True
    note_kiro_cli_session_started()
    assert kiro_cli_outside_installation(_cfg(_BUNDLE)) is False


@pytest.mark.asyncio
async def test_the_kiro_cli_harness_spawn_marks_kiro_cli_in_use(_floor_monkeypatch, tmp_path):
    from kiro_crew.acp import client as acp_client
    from kiro_crew.acp import spec_read_remedy
    from kiro_crew.acp.harness.base import SpawnContext
    from kiro_crew.acp.harness.kiro import KiroHarness
    from kiro_crew.acp.session_handle import AcpRuntimeError
    from kiro_crew.crewmate_harness import kiro_cli_session_started

    async def found(**_kwargs: Any) -> str:
        return "/opt/kiro/bin/kiro-cli"

    _floor_monkeypatch.setattr(acp_client, "_resolve_kiro_bin_for_spawn", found)
    _floor_monkeypatch.setattr("kiro_crew.agent.ensure_agent_materialized", lambda agent: None)
    # Stops the spawn right after the binary is chosen, before any process starts.
    _floor_monkeypatch.setattr(spec_read_remedy, "managed_spec_refusal", lambda *a: "stop here")
    ctx = SpawnContext(agent="kirocrew", work_dir=tmp_path, model=None, environ={}, home=tmp_path)

    with pytest.raises(AcpRuntimeError, match="stop here"):
        await KiroHarness().resolve_spawn(ctx)

    assert kiro_cli_session_started() is True


def test_an_unreadable_config_keeps_the_readers(_floor_monkeypatch) -> None:
    from kiro_crew import crewmate_harness
    from kiro_crew.config import KiroCrewConfig

    def boom(cls):
        raise RuntimeError("unreadable")

    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(boom))
    assert crewmate_harness.kiro_cli_outside_installation() is False


# ── the readiness probe and its Update action ──────────────────────────────


def _service(
    tmp_path: Path, calls: list[list[str]], *, established: bool = True
) -> KiroPrerequisiteService:
    from kiro_crew.config.loader import config_dir

    _make_executable(tmp_path / ".local" / "bin" / "kiro-cli")
    if established:
        # The owner-only marker a finished first-run setup leaves in the data home.
        (config_dir() / ".kiro_cli_setup_complete").write_text("complete\n", "utf-8")

    async def run(_command: str, args: list[str], **_kwargs: Any) -> ProcessResult:
        calls.append(args)
        return ProcessResult(ok=True, output="kiro-cli 2.0.0")

    return KiroPrerequisiteService(
        platform_name="linux",
        environ={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        home=tmp_path,
        data_home=config_dir(),
        process_runner=run,
        audit_writer=_no_audit,
    )


@pytest.mark.asyncio
async def test_the_readiness_probe_spawns_no_kiro_cli(tmp_path, bundle) -> None:
    calls: list[list[str]] = []
    service = _service(tmp_path, calls)

    status = await service.snapshot(force=True)

    assert calls == []
    # The answer a host without kiro-cli gets, which the bundle route is built for.
    assert status["installed"] is False
    assert status["ready"] is False
    assert status["initial_setup_complete"] is True


@pytest.mark.asyncio
async def test_the_readiness_probe_spawns_no_kiro_cli_on_a_claude_main(
    _floor_monkeypatch, tmp_path
) -> None:
    """A Claude main beside KAS crewmates runs no kiro-cli, so warm-up asks none."""
    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    _write_config({"acp_backend": "claude", "member_acp_backend": "kas"})
    calls: list[list[str]] = []
    service = _service(tmp_path, calls)

    status = await service.snapshot(force=True)

    assert calls == []
    assert status["installed"] is False


@pytest.mark.asyncio
async def test_a_live_inherited_kiro_cli_chat_keeps_the_probe(tmp_path, bundle) -> None:
    """The turn gate of a live Kiro CLI chat with no pick reads this probe."""
    from kiro_crew.crewmate_harness import note_kiro_cli_session_started

    note_kiro_cli_session_started()
    calls: list[list[str]] = []
    service = _service(tmp_path, calls)

    status = await service.snapshot(force=True)

    assert ["--version"] in calls
    assert status["installed"] is True


@pytest.mark.asyncio
async def test_first_run_spawns_no_kiro_cli_either(tmp_path, bundle) -> None:
    """No selectable harness runs kiro-cli, so first run neither probes an old copy
    nor reports it, and the snapshot names the engine-only state instead."""
    calls: list[list[str]] = []
    service = _service(tmp_path, calls, established=False)

    status = await service.snapshot(force=True)

    assert calls == []
    assert status["installed"] is False
    assert status["kiro_cli_unused"] is True
    assert status["kas_bundle_route"] is True
    assert "kiro_cli_offered" not in status


@pytest.mark.asyncio
async def test_first_run_on_another_harness_reports_no_kiro_cli_either(tmp_path) -> None:
    _write_config({"acp_backend": "claude"})
    calls: list[list[str]] = []
    service = _service(tmp_path, calls, established=False)

    status = await service.snapshot(force=True)

    assert calls == []
    assert status["kiro_cli_unused"] is True
    assert status["kas_bundle_route"] is False


@pytest.mark.asyncio
async def test_a_saved_kas_bundle_off_spawns_no_kiro_cli(tmp_path) -> None:
    # KAS never runs kiro-cli's relay, so a saved ``kas_bundle: false`` changes nothing.
    _write_config({"acp_backend": "kas", "kas_bundle": False})
    calls: list[list[str]] = []
    service = _service(tmp_path, calls)

    await service.snapshot(force=True)

    assert calls == []


@pytest.mark.asyncio
async def test_the_update_action_runs_no_kiro_cli_update(tmp_path, bundle) -> None:
    calls: list[list[str]] = []
    service = _service(tmp_path, calls)

    result = await service.update_cli("owner")

    assert calls == []
    from kiro_crew.kiro_prerequisite_status import KAS_BUNDLE_CLI_UPDATE_REFUSAL

    assert result["cli_update_error"] == KAS_BUNDLE_CLI_UPDATE_REFUSAL


# ── kirocrew doctor's sign-in rows ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("installed", "row"),
    [
        ("/opt/kiro/bin/kiro-cli", "not checked (no selected harness runs kiro-cli)"),
        (None, "kiro-cli not installed"),
    ],
)
def test_doctor_asks_no_kiro_cli_whoami(_floor_monkeypatch, capsys, bundle, installed, row) -> None:
    from kiro_crew import cli_doctor

    asked: list[str] = []

    def signed_in() -> bool:
        asked.append("whoami")
        return True

    _floor_monkeypatch.setattr(cli_doctor, "_kiro_cli_signed_in", signed_in)
    _floor_monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
    _floor_monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: None)
    _floor_monkeypatch.setattr(
        "kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: False
    )
    _floor_monkeypatch.setattr(
        "kiro_crew.acp_backends.selectable_backend_values", lambda: ["", "kas"]
    )
    _floor_monkeypatch.setattr("kiro_crew.kiro_cli.resolve_kiro_cli", lambda: installed)
    _floor_monkeypatch.setattr(cli_doctor, "resolve_kiro_cli", lambda: installed)

    cli_doctor._doctor_agent_auth()

    out = capsys.readouterr().out
    assert asked == []
    assert f"kiro auth:   ⏭  kiro-cli's own sign-in; {row}" in out


def test_doctor_reads_kas_sign_in_from_the_vault_on_a_claude_main(
    _floor_monkeypatch, capsys
) -> None:
    """KAS crewmates run Crew's own engine: the KAS row never asks kiro-cli."""
    from kiro_crew import cli_doctor

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    _write_config({"acp_backend": "claude", "member_acp_backend": "kas"})
    asked: list[str] = []

    def signed_in() -> bool:
        asked.append("whoami")
        return True

    _floor_monkeypatch.setattr(cli_doctor, "_kiro_cli_signed_in", signed_in)
    _floor_monkeypatch.setattr("kiro_crew.auth.bridge.vault_holds_identity", lambda: False)
    _floor_monkeypatch.setattr("kiro_crew.auth.bridge.describe_vault_identity", lambda: None)
    _floor_monkeypatch.setattr(
        "kiro_crew.auth.bridge.api_key_sign_in_applies", lambda environ: False
    )
    _floor_monkeypatch.setattr("kiro_crew.acp_backends.selectable_backend_values", lambda: ["kas"])
    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.resolve_kiro_cli", lambda: "/opt/kiro/bin/kiro-cli"
    )
    _floor_monkeypatch.setattr(cli_doctor, "resolve_kiro_cli", lambda: "/opt/kiro/bin/kiro-cli")

    cli_doctor._doctor_agent_auth()

    out = capsys.readouterr().out
    assert asked == []
    assert "kas auth:    ⏹ Kiro Crew vault; not signed in" in out
    assert "relay" not in out


# ── the diagnostics bundle's version line ───────────────────────────────────


def test_diagnostics_runs_no_kiro_cli_version(_floor_monkeypatch, tmp_path, bundle) -> None:
    from kiro_crew import diagnostics

    binary = tmp_path / "kiro-cli"
    _make_executable(binary)
    ran: list[object] = []
    _floor_monkeypatch.setattr(diagnostics, "pin_kiro_cli", lambda: (str(binary), False))
    _floor_monkeypatch.setattr(
        diagnostics.subprocess, "run", lambda *a, **k: ran.append(a) or pytest.fail("spawned")
    )

    line = diagnostics._kiro_cli_version()

    assert ran == []
    assert "not run" in line and "kas_engine" in line


def test_diagnostics_runs_no_kiro_cli_version_on_a_claude_main_with_kas_crewmates(
    _floor_monkeypatch, tmp_path
) -> None:
    """The main harness is not KAS, yet no role runs kiro-cli: still not spawned."""
    from kiro_crew import diagnostics

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    _write_config({"acp_backend": "claude", "member_acp_backend": "kas"})
    binary = tmp_path / "kiro-cli"
    _make_executable(binary)
    _floor_monkeypatch.setattr(diagnostics, "pin_kiro_cli", lambda: (str(binary), False))
    _floor_monkeypatch.setattr(
        diagnostics.subprocess, "run", lambda *a, **k: pytest.fail("spawned kiro-cli")
    )

    assert diagnostics._kiro_cli_version() == (
        "installed, not run (nothing here runs kiro-cli; see kas_engine)"
    )


def test_a_claude_main_runs_no_kiro_cli_once_this_process_started_one_it_does() -> None:
    from kiro_crew.crewmate_harness import (
        kiro_cli_outside_installation,
        note_kiro_cli_session_started,
    )

    cfg = _cfg({"acp_backend": "claude", "member_acp_backend": "kas"})
    assert kiro_cli_outside_installation(cfg) is True
    note_kiro_cli_session_started()
    assert kiro_cli_outside_installation(cfg) is False


def test_doctor_reports_the_engine_kas_crewmates_need_on_a_claude_main(
    _floor_monkeypatch, capsys
) -> None:
    """A Claude main beside KAS crewmates still gets the KAS engine section."""
    from kiro_crew import cli_doctor
    from kiro_crew.agent_sdk import kas_bundle

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    _write_config({"acp_backend": "claude", "member_acp_backend": "kas"})
    _floor_monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
    issues: list[str] = []

    cli_doctor._doctor_kas(issues)

    out = capsys.readouterr().out
    assert "bundle:      ❌" in out
    assert issues and "KAS engine" in issues[0]


def test_diagnostics_names_the_engine_kas_crewmates_run_on_a_claude_main(
    _floor_monkeypatch,
) -> None:
    from kiro_crew import diagnostics
    from kiro_crew.agent_sdk import kas_bundle

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    _write_config({"acp_backend": "claude", "member_acp_backend": "kas"})
    _floor_monkeypatch.setattr(kas_bundle, "installed_engine_label", lambda: None)

    assert diagnostics._kas_engine_version().startswith("not installed (release pins KAS ")


def test_diagnostics_says_not_selected_when_no_role_runs_kas(_floor_monkeypatch) -> None:
    from kiro_crew import diagnostics

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    _write_config({"acp_backend": "claude", "member_acp_backend": "claude"})

    assert diagnostics._kas_engine_version() == "not selected"


# ── the registry marker's account type ─────────────────────────────────────


def test_the_registry_cache_key_follows_the_sign_in_it_reads(
    _floor_monkeypatch, tmp_path, bundle
) -> None:
    """A cached verdict read from the vault is not reused once the vault or the
    source changes: a vault sign-in, a chat on Kiro CLI, or a config that runs
    kiro-cli again."""
    from kiro_crew import kiro_cli
    from kiro_crew.config.loader import config_dir
    from kiro_crew.members_parts import member_sessions

    before = kiro_cli._sign_in_fingerprint(tmp_path, {})
    vault = config_dir() / "kas" / ".vault" / "secrets.enc"
    vault.parent.mkdir(parents=True, exist_ok=True)
    vault.write_bytes(b"sealed")

    signed_in = kiro_cli._sign_in_fingerprint(tmp_path, {})
    assert signed_in != before

    _floor_monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {"web:a": "kiro"})
    picked = kiro_cli._sign_in_fingerprint(tmp_path, {})
    assert picked != signed_in

    from kiro_crew.crewmate_harness import note_kiro_cli_session_started

    note_kiro_cli_session_started()
    spawned = kiro_cli._sign_in_fingerprint(tmp_path, {})
    assert spawned != picked

    _write_config({"acp_backend": "kas"})
    assert kiro_cli._sign_in_fingerprint(tmp_path, {}) != spawned


@pytest.mark.parametrize(
    ("vault", "expected"),
    [
        ({"account_type": "BuilderId"}, True),
        ({"account_type": "IamIdentityCenter"}, False),
        ({}, False),
        (None, False),
    ],
)
def test_the_registry_marker_reads_the_vault(_floor_monkeypatch, bundle, vault, expected) -> None:
    from kiro_crew.cloud import login_target

    _floor_monkeypatch.setattr(login_target, "pin_kiro_cli", lambda: ("/opt/kiro-cli", False))
    _floor_monkeypatch.setattr(
        login_target, "_sandboxed_whoami", lambda binary: pytest.fail("kiro-cli whoami ran")
    )
    _floor_monkeypatch.setattr(login_target, "local_vault_identity", lambda: vault)

    assert login_target.whoami_names_personal_account() is expected
