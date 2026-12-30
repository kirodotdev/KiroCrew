"""Which roles run what: one read, and no new reader keyed on the main harness alone.

``crewmate_harness.configured_harness_choices`` is the one read of every role's
harness (main, crewmate, where each Bot runs, the knowledge extraction pool's pick,
an enabled failover member). The readers that ask whether kiro-cli or KAS is part of
this installation go through it, so a Claude main beside KAS crewmates (or a KAS main
beside a Claude Bot) is judged by every role. The scan below pins the config reads that still key on the MAIN harness being
KAS, each with the reason the main harness is the right question there; a new one
fails until it is either routed through the shared read or listed with its reason.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.agent_sdk import backends as registry

_ROLES = ("main", "member", "bot_pin", "failover")


def _cfg(role: str, backend: str, other: str = "claude") -> Any:
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.config.loader_builders import _build_agent_config

    agent: dict[str, Any] = {"acp_backend": other, "member_acp_backend": other}
    agents: dict[str, Any] = {}
    if role == "main":
        agent["acp_backend"] = backend
    elif role == "member":
        agent["member_acp_backend"] = backend
    elif role == "bot_pin":
        agents["nova"] = KiroCrewAgentConfig(
            member_id="nova-0123456789ab", kiro_agent="nova", acp_backend=backend
        )
    else:
        agent["acp_failover"] = {"enabled": True, "chain": [other, backend]}
    return SimpleNamespace(agent=_build_agent_config(agent), agents=agents)


@pytest.fixture(autouse=True)
def _two_harnesses(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})


@pytest.mark.parametrize("role", _ROLES)
def test_kas_in_any_role_is_seen_by_every_reader(_floor_monkeypatch, role: str) -> None:
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import configured_harness_choices

    cfg = _cfg(role, "kas")
    assert "kas" in configured_harness_choices(cfg)
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert kas_bundle.kas_selected_for_a_role() is True
    # A Claude role is still there, so PATH's Node is still used.
    assert kas_bundle.kas_selected_for_every_role() is False


def test_kas_in_every_role_lets_path_node_go_unused(_floor_monkeypatch) -> None:
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = _cfg("main", "kas", other="kas")
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert kas_bundle.kas_selected_for_a_role() is True
    assert kas_bundle.kas_selected_for_every_role() is True


@pytest.mark.parametrize("role", _ROLES)
def test_no_role_on_kas_is_seen_as_such(_floor_monkeypatch, role: str) -> None:
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = _cfg(role, "claude")
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert kas_bundle.kas_selected_for_a_role() is False
    assert kas_bundle.kas_selected_for_every_role() is False


@pytest.mark.parametrize("role", _ROLES)
def test_no_role_runs_kiro_cli_whichever_role_picks_kas(role: str) -> None:
    from kiro_crew.crewmate_harness import kiro_cli_outside_installation, kiro_cli_runs_anywhere

    cfg = _cfg(role, "kas")
    assert kiro_cli_runs_anywhere(cfg) is False
    assert kiro_cli_outside_installation(cfg) is True


@pytest.mark.parametrize(
    ("role", "runs_on_kas"),
    [("main", True), ("bot_pin", True), ("member", False), ("failover", False)],
)
def test_the_usage_reader_and_its_key_follow_a_session_on_kas(
    _floor_monkeypatch, role: str, runs_on_kas: bool
) -> None:
    """A Bot on KAS beside a Claude main spends Kiro Crew's sign-in, or the key its
    spawn is handed, so the Kiro usage reader reads that account. A Bot harness no
    Bot inherits and a failover member run nothing on KAS (``kas_runs_here``)."""
    from kiro_crew.agent_sdk import engine_sign_in, kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.sessions_parts.vault_usage import _vault_owns_usage_sync

    cfg = _cfg(role, "kas")
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    _floor_monkeypatch.setattr(kas_bundle, "kas_route", lambda: SimpleNamespace(bundle=True))
    _floor_monkeypatch.setenv("KIRO_API_KEY", "FAKE-kiro-api-key-under-test")
    assert _vault_owns_usage_sync() is runs_on_kas
    expected_key = "FAKE-kiro-api-key-under-test" if runs_on_kas else ""
    assert engine_sign_in.engine_route_api_key() == expected_key


#: Config reads that decide on the MAIN harness being KAS, per file, with why the
#: main harness is the question there. A new read fails the scan below.
_MAIN_HARNESS_READS: dict[str, tuple[int, str]] = {
    "agent_sdk/kas_bundle.py": (1, "kas_bundle_route: the next MAIN spawn's route"),
    "connections/status.py": (1, "the connection card for the default harness"),
    "crewmate_harness.py": (1, "the installation's own harness for a query with no backend"),
    "dashboard/agent_admin/agent_detail.py": (1, "the default harness's agent detail"),
    "dashboard/agent_spec_grants.py": (1, "which tools a NEW chat (the main harness) runs unasked"),
    "dashboard/handlers/kas_bundle.py": (1, "whether a NEW chat (the main harness) needs sign-in"),
    "dashboard/handlers/kiro_prerequisite.py": (
        1,
        "the LTS sign-in screen's route for a NEW chat (the main harness)",
    ),
    "kiro_on_kas_notice.py": (1, "the stored MAIN pick of Kiro CLI moved onto KAS"),
    "kiro_prerequisite_probe.py": (1, "the too-old latch raised for a KAS main"),
    "kiro_prerequisite_service.py": (2, "first-run setup of the configured MAIN harness"),
    "session_allocation_parts/cold_start_reads.py": (1, "a cold MAIN session's spawn"),
    "session_allocation_parts/get_or_create.py": (1, "a cold MAIN session's spawn"),
    "session_allocation_parts/memory_policy.py": (1, "a cold MAIN session's spawn"),
}

_MAIN_HARNESS_READ = re.compile(
    r"agent\.acp_backend\s*[!=]=\s*(?:_backends\.)?ACP_BACKEND_KAS"
    r"|agent,\s*\"acp_backend\",\s*\"\"\)\s*[!=]=\s*_backends\.ACP_BACKEND_KAS"
    # Called, or handed to a thread as a callable.
    r"|\.kas_bundle_route(?:\(\)|\))"
    # A role tuple of only the main and crewmate fields, for any harness.
    r"|ACP_BACKEND_\w+\s+(?:not\s+)?in\s*\(\s*(?:\w+\.)?agent\.acp_backend"
)


def test_no_new_reader_keys_on_the_main_harness_alone() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
    found: dict[str, int] = {}
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        hits = [
            m
            for m in _MAIN_HARNESS_READ.finditer(text)
            if not text[: m.start()].rstrip().endswith("def")
        ]
        if hits:
            found[path.relative_to(root).as_posix()] = len(hits)
    expected = {name: count for name, (count, _why) in _MAIN_HARNESS_READS.items()}
    assert found == expected, (
        "A reader decides on the main harness alone. Route it through "
        "crewmate_harness.configured_harness_choices (kas_selected_for_a_role, "
        "kiro_cli_runs_anywhere), or list it in _MAIN_HARNESS_READS with the reason "
        "the main harness is the question there."
    )


@pytest.mark.parametrize("role", _ROLES)
def test_doctor_reports_the_kas_engine_whichever_role_picks_kas(
    _floor_monkeypatch, role: str
) -> None:
    """A Bot pin or a failover member on KAS gets doctor's KAS backend section, the
    same read as the Connectivity row that points at it."""
    from kiro_crew import cli_doctor
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = _cfg(role, "kas")
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    reported: list[list[str]] = []
    _floor_monkeypatch.setitem(
        cli_doctor._doctor_kas.__globals__, "_report_kas_backend", reported.append
    )
    issues: list[str] = []
    cli_doctor._doctor_kas(issues)
    assert reported == [issues]


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_doctor_requires_a_harness_whichever_role_picks_it(
    _floor_monkeypatch, role: str, harness: str
) -> None:
    """A role's harness is required; a failover member is optional, because the
    failover resolver skips a successor that cannot start."""
    from kiro_crew import cli_doctor

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude", "codex"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude", "codex"})
    read = {
        "claude": cli_doctor._selected_roles_run_claude,
        "codex": cli_doctor._selected_roles_run_codex,
    }[harness]
    assert read(_cfg(role, harness, other="kas")) is (role != "failover")
    assert read(_cfg(role, "kas", other="kas")) is False


def _deny_kas_leaving(_floor_monkeypatch, *left: str) -> None:
    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", *left})
    _floor_monkeypatch.setattr(registry, "_selectable", set(left))


def test_a_denied_kas_lands_a_bot_on_a_harness_that_carries_it(_floor_monkeypatch) -> None:
    """KAS denied, Goose and Pi left: the gate's own landing (Goose) cannot run a
    Bot, so a Goose pin runs on Pi, never back on the harness it was moved off."""
    from kiro_crew.crewmate_harness import CrewBackendPin, bot_fallback_backend, kas_pin_landing

    _deny_kas_leaving(_floor_monkeypatch, "goose", "pi")
    assert registry.resolve_selected_backend(registry.ACP_BACKEND_KAS) == "goose"
    assert bot_fallback_backend() == "pi"
    pin = CrewBackendPin("nova", "goose").checked()
    assert (pin.backend, pin.harness_fallback) == ("pi", True)
    assert kas_pin_landing() == "pi"


def test_a_denied_kas_with_no_harness_that_carries_a_bot_refuses_the_pin(
    _floor_monkeypatch,
) -> None:
    from kiro_crew.crewmate_harness import (
        CrewBackendPin,
        CrewmateHarnessUnavailable,
        bot_fallback_backend,
        kas_pin_landing,
    )

    _deny_kas_leaving(_floor_monkeypatch, "goose", "opencode")
    assert bot_fallback_backend() is None
    with pytest.raises(CrewmateHarnessUnavailable):
        CrewBackendPin("nova", "goose").checked()
    assert kas_pin_landing() == ""


def test_a_selectable_kas_still_takes_the_bot(_floor_monkeypatch) -> None:
    from kiro_crew.crewmate_harness import CrewBackendPin, bot_fallback_backend

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "goose", "pi"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "goose", "pi"})
    assert bot_fallback_backend() == "kas"
    assert CrewBackendPin("nova", "goose").checked().backend == "kas"


def test_a_bot_pin_counts_the_harness_it_lands_on_issue_55131(_floor_monkeypatch) -> None:
    """A Bot pinned to a harness Bots cannot run on starts on KAS, so every reader
    sees KAS, and KAS for both fields leaves no role on PATH's Node; a pin that
    cannot start here counts nothing."""
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import CrewBackendPin, configured_harness_choices

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude", "goose"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude", "goose"})
    cfg = _cfg("bot_pin", "goose")
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert kas_bundle.kas_selected_for_a_role() is True
    assert CrewBackendPin("nova", "goose").checked().backend == "kas"
    cfg = _cfg("bot_pin", "goose", other="kas")
    assert kas_bundle.kas_selected_for_every_role() is True
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude"})
    assert configured_harness_choices(_cfg("bot_pin", "goose")) == ["claude", "claude"]


def test_an_unpinned_bot_kept_on_kas_by_its_worker_spec_is_counted_issue_55131(
    _floor_monkeypatch,
) -> None:
    """An unpinned Bot whose worker spec only KAS carries runs on KAS, so the role
    read counts KAS for it."""
    from kiro_crew import crewmate_harness
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    cfg = _cfg("main", "claude")
    cfg.agents = {"nova": KiroCrewAgentConfig(member_id="nova-0123456789ab", kiro_agent="nova")}
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    _floor_monkeypatch.setattr(
        crewmate_harness, "worker_spec_kas_fields", lambda _config, _crew: ("hooks",)
    )
    _floor_monkeypatch.setattr(crewmate_harness, "_fallback_logged", set())
    assert crewmate_harness.inherited_falls_back(cfg, "nova") is True
    assert kas_bundle.kas_selected_for_a_role() is True


def test_the_extraction_pool_counts_the_harness_it_runs_on_issue_55131(
    _floor_monkeypatch,
) -> None:
    """Claude roles and ``knowledge.extraction_backend: "kiro"``: the pool reads the
    pick as KAS and runs it on its own KAS process, so the role read counts KAS. A
    pick the pool refuses (Codex does not honor the zero-tool spec) counts nothing."""
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import configured_harness_choices

    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "claude", "codex"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "claude", "codex"})
    cfg = _cfg("main", "claude")
    cfg.knowledge = SimpleNamespace(extraction_backend="kiro")
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert kas_bundle.kas_selected_for_a_role() is True
    cfg.knowledge = SimpleNamespace(extraction_backend="codex")
    assert configured_harness_choices(cfg) == ["claude", "claude"]


def test_an_unpinned_bot_on_a_denied_kas_runs_where_a_bot_pin_lands_issue_55131(
    _floor_monkeypatch,
) -> None:
    """KAS denied, Goose and Pi left, Goose for the main chat and no Bot harness
    stored: an unpinned Bot and its worker run on Pi, where a Goose pin lands, not
    on the gate's own landing (Goose), which cannot carry the worker. The main chat
    keeps Goose."""
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.config.loader_builders import _build_agent_config
    from kiro_crew.mate_worker import crewmate_worker_backend, worker_kit_backend_refusal

    _deny_kas_leaving(_floor_monkeypatch, "goose", "pi")
    cfg: Any = SimpleNamespace(
        agent=_build_agent_config({"acp_backend": "goose"}),
        agents={"nova": KiroCrewAgentConfig(member_id="nova-0123456789ab", kiro_agent="nova")},
    )
    assert (cfg.agent.acp_backend, cfg.agent.member_acp_backend) == ("goose", "pi")
    backend = crewmate_worker_backend(cfg, "nova")
    assert backend == "pi"
    assert worker_kit_backend_refusal(backend, cfg, "nova") is None


def test_the_bot_fallback_warning_names_the_landing_once_a_policy_narrows_issue_55131(
    _floor_monkeypatch, caplog
) -> None:
    """A config load before the policy narrows the registry lands the Bots on KAS
    and warns so; a later load lands them on Pi and warns again, naming Pi."""
    from kiro_crew.config import loader_builders

    _floor_monkeypatch.setattr(loader_builders, "_member_fallback_logged", set())
    _floor_monkeypatch.setattr(registry, "_baseline", {"kas", "goose", "pi"})
    _floor_monkeypatch.setattr(registry, "_selectable", {"kas", "goose", "pi"})
    with caplog.at_level(logging.WARNING, logger=loader_builders.logger.name):
        loader_builders._build_agent_config({"acp_backend": "goose"})
        _floor_monkeypatch.setattr(registry, "_selectable", {"goose", "pi"})
        loader_builders._build_agent_config({"acp_backend": "goose"})
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == loader_builders.logger.name and "Crew bots cannot run on" in r.getMessage()
    ]
    assert len(lines) == 2
    assert "run on 'kas' instead" in lines[0] and "run on 'pi' instead" in lines[1]
