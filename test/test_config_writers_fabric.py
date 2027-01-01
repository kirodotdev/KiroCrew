"""A place that changes a configuration it was given or loaded takes its own copy first.

With the runtime fabric on, one loaded object answers every caller
(``test_config_shared_load_fabric.py``). Each case here runs one place that changes such an
object, on the object everyone shares, which must hold the same afterwards; a write into it
raises too (``conftest_resets_shared_config``). The places main's own tests reach with a
loaded configuration are in ``test_config_writers_fabric_main_cases_on.py``.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_config_shared_writes_fabric import (  # noqa: F401 -- home is a fixture
    _RICH,
    _load,
    _parts,
    _shared,
    _whole,
    _write,
    home,
)

from kiro_crew import cli_chat, mate_config, mate_config_migration
from kiro_crew.config import shared_config_fabric
from kiro_crew.config.loader import KiroCrewConfig

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def shared(home) -> Iterator[KiroCrewConfig]:  # noqa: F811
    """What every load answers as the test begins. It holds the same when the test is over."""
    config = _shared()
    before = copy.deepcopy(_whole(config))
    yield config
    assert _whole(config) == before


def _is_private(config: KiroCrewConfig) -> bool:
    return not any(isinstance(part, shared_config_fabric._Shared) for _, part in _parts(config))


# ── What is handed the object ──


def test_the_gateway_works_on_an_object_of_its_own(shared, monkeypatch):
    """A live settings apply writes channel sections into the one the gateway holds."""
    from kiro_crew.slack import gateway

    monkeypatch.setattr(KiroCrewConfig, "load_credentials", lambda self, **_: {})
    held = gateway.GatewayOrchestrator(shared, no_dashboard=True, no_crons=True, no_open=True)._cfg
    assert held == shared
    assert _is_private(held)


def test_the_platform_boot_adopts_the_policy_on_an_object_of_its_own(shared, monkeypatch):
    """The boot writes two answers: the edition's speech section and the allowed harness."""
    from kiro_crew import agent_backend_governance, speech_providers
    from kiro_crew.platform import bootstrap

    context = MagicMock()
    monkeypatch.setattr(bootstrap, "_composed_and_checked", lambda cfg: (context, ()))
    monkeypatch.setattr(bootstrap, "set_context", lambda ctx: None)
    monkeypatch.setattr(speech_providers, "edition_changes_stt", lambda: True)
    monkeypatch.setattr(agent_backend_governance, "narrow_selectable_backends", lambda: True)
    assert bootstrap.bootstrap_context(shared) is context
    # The boot logs what fails in it and goes on, so a refused write is asked for here.
    assert shared_config_fabric.take_refused() == []


def test_the_crewmate_migration_works_on_an_object_of_its_own(shared, monkeypatch):
    """It writes each new identity and each repoint into the configuration it works on."""
    worked_on: list[KiroCrewConfig] = []
    monkeypatch.setattr(mate_config_migration, "_mint_candidates", worked_on.append)
    monkeypatch.setattr(mate_config_migration, "_candidates", lambda cfg, to_mint: {})
    for given in (shared, None):
        mate_config_migration.migrate_existing_crewmates(given)
    assert [_is_private(config) for config in worked_on] == [True, True]


def test_a_session_manager_adopts_a_new_threshold_on_an_object_of_its_own(shared, monkeypatch):
    """After a live apply it holds the watcher's snapshot, which every load answers."""
    from kiro_crew import session

    monkeypatch.setattr(session, "published_autocompact_pct", lambda: 55.0)
    manager: Any = SimpleNamespace(_cfg=shared, _adopted_autocompact_pct=70.0)
    session.SessionManager._sync_autocompact_pct(manager)
    assert manager._cfg.session.autocompact_pct == 55.0
    assert shared.session.autocompact_pct != 55.0
    held = manager._cfg
    session.SessionManager._sync_autocompact_pct(manager)
    assert manager._cfg is held


# ── What loads it ──


@pytest.mark.parametrize("apply", ["share", "share under the lock", "sharing switch", "refresh"])
def test_a_broker_apply_keeps_an_object_of_its_own(home, apply):  # noqa: F811
    """Each loads the settings again and holds them; the next channel apply writes into them."""
    from test_mcp_broker_torn_config import _orch

    orch = _orch(KiroCrewConfig())
    _write(home / "config.json", {**_RICH, "timezone": "Asia/Tokyo"})
    loaded = _shared()
    before = copy.deepcopy(_whole(loaded))
    orch._replace_mcp_targets = AsyncMock(return_value={"applied": True, "sessions_reset": 0})
    run = {
        "share": lambda: orch._apply_mcp_stub(servers=["alpha-mcp"]),
        "share under the lock": lambda: orch._apply_mcp_stub(restart=True),
        "sharing switch": lambda: orch._apply_mcp_gateway_enabled(False),
        "refresh": lambda: orch._refresh_mcp_resolutions(),
    }[apply]
    asyncio.run(run())
    assert orch._cfg.timezone == "Asia/Tokyo"
    assert _is_private(orch._cfg)
    assert _load() is loaded and _whole(loaded) == before


def test_a_chat_with_a_model_of_its_own_changes_nobody_elses(shared, monkeypatch):
    class Started(Exception):
        """The chat has come as far as its provider."""

    asked: list[str] = []

    def factory(config: KiroCrewConfig) -> Any:
        asked.append(config.agent.model)
        raise Started

    monkeypatch.setattr("kiro_crew.metrics.notice.print_notice_in_background", lambda cfg: None)
    monkeypatch.setattr(cli_chat, "build_provider_factory", factory)
    for model in ("picked", None):
        with pytest.raises(Started):
            asyncio.run(cli_chat._chat("hello", model))
    assert asked == ["picked", shared.agent.model]


def test_an_imported_picture_is_put_on_an_object_of_its_own(shared, monkeypatch):
    from kiro_crew.dashboard.handlers import crewmate_import_files

    saved: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.memory_stores.persist_member_config",
        lambda cfg, key, **_: saved.append(dict(cfg.agents[key].avatar)),
    )
    pin = asyncio.run(crewmate_import_files._set_avatar("helper", "png", _PNG))
    assert [avatar["file"] for avatar in saved] == [pin]
    assert not shared.agents["helper"].avatar


@pytest.mark.parametrize("step", ["migration", "create"])
def test_a_crewmate_is_repointed_on_an_object_of_its_own(shared, home, step):  # noqa: F811
    assert shared.agents["helper"].kiro_agent == "kirocrew"
    if step == "migration":
        mate_config_migration._repoint("helper", source="kirocrew", store="default")
    else:
        assert mate_config.adopt_own_file("helper") == "copied"
    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["agents"]["helper"]["kiro_agent"] == "helper"
    assert _load().agents["helper"].kiro_agent == "helper"
