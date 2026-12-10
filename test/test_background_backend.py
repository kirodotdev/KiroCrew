"""A stored Kiro CLI pick runs its background turns on KAS where kiro-cli's v3 engine runs.

``kiro_crew.background_backend`` decides the harness of every ``kirocrew-lite``
background turn: the shared ``_bg`` runtime (``_configured_bg_backend_raw``) and the
factory-built background sessions (``_bg_backend_override``). Chats keep the pick,
and every other harness keeps its own background turns.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import background_backend
from kiro_crew.agent_sdk import backends
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader_builders import KIRO_CLI_PICK_STORED_ATTR
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority

_RUNS_ON_KAS = "Background turns run on Kiro Agent through kiro-cli; chats stay on Kiro CLI"
_NO_V3 = "Background turns stay on Kiro CLI: kiro-cli has not run its v3 engine here"
_NO_KAS = "Background turns stay on Kiro CLI: Kiro Agent cannot run on this install"
_BUNDLE = "Background turns stay on Kiro CLI: agent.kas_bundle is on"


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(background_backend, "_last_logged", "")


def _started(monkeypatch) -> None:
    """The gateway's KAS floor recorded one v3 start kiro-cli did not refuse."""
    monkeypatch.setattr(backends, "_kiro_cli_kas_started", True)
    monkeypatch.setattr(backends, "_kiro_cli_offers_kas", True)


def _kas_not_selectable(monkeypatch) -> None:
    selectable = backends.selectable_backends() - {ACP_BACKEND_KAS}
    monkeypatch.setattr(background_backend, "selectable_backends", lambda: selectable)


def _pick(configured: str = ACP_BACKEND_KIRO, *, pick: bool = True, bundle: bool = False) -> str:
    return background_backend.background_acp_backend(
        configured, kiro_cli_pick=pick, kas_bundle=bundle
    )


def _logged(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == background_backend.__name__]


def _manager(backend: str, *, pick: bool = True) -> tuple[SessionManager, list[dict]]:
    calls: list[dict] = []
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = backend
    setattr(cfg.agent, KIRO_CLI_PICK_STORED_ATTR, pick and backend == ACP_BACKEND_KIRO)

    def factory(*args: object, **kwargs: object) -> MagicMock:
        calls.append(dict(kwargs))
        provider = MagicMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        return provider

    return SessionManager(cfg, provider_factory=factory), calls


class TestTheRule:
    def test_a_kiro_cli_pick_runs_on_kas_once_v3_started(self, monkeypatch):
        _started(monkeypatch)
        assert _pick() == ACP_BACKEND_KAS

    def test_an_edition_keeping_chats_on_kiro_cli_does_not_keep_the_background(self, monkeypatch):
        """An edition may point the pick's remap at Kiro CLI; the start fact still decides."""
        _started(monkeypatch)
        monkeypatch.setattr(backends, "KIRO_SELECTION_BACKEND", ACP_BACKEND_KIRO)
        assert backends.kiro_cli_pick_backend() == ACP_BACKEND_KIRO
        assert _pick() == ACP_BACKEND_KAS

    def test_the_floor_a_degraded_choice_takes_is_not_a_pick(self, monkeypatch, caplog):
        _started(monkeypatch)
        caplog.set_level(logging.INFO, logger=background_backend.__name__)
        assert _pick(pick=False) == ACP_BACKEND_KIRO
        assert _logged(caplog) == []

    def test_no_v3_start_keeps_kiro_cli(self, caplog):
        caplog.set_level(logging.INFO, logger=background_backend.__name__)
        for _ in range(3):
            assert _pick() == ACP_BACKEND_KIRO
        assert _logged(caplog) == [_NO_V3]

    def test_kas_not_selectable_keeps_kiro_cli(self, monkeypatch, caplog):
        _started(monkeypatch)
        _kas_not_selectable(monkeypatch)
        caplog.set_level(logging.INFO, logger=background_backend.__name__)
        for _ in range(3):
            assert _pick() == ACP_BACKEND_KIRO
        assert _logged(caplog) == [_NO_KAS]

    def test_the_bundle_route_keeps_kiro_cli(self, monkeypatch, caplog):
        """With agent.kas_bundle on, a KAS spawn would take Crew's own engine and sign-in."""
        _started(monkeypatch)
        caplog.set_level(logging.INFO, logger=background_backend.__name__)
        assert _pick(bundle=True) == ACP_BACKEND_KIRO
        assert _logged(caplog) == [_BUNDLE]

    @pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
    def test_every_other_harness_keeps_its_own(self, monkeypatch, backend):
        _started(monkeypatch)
        assert _pick(backend) == backend

    def test_a_refusal_after_boot_moves_it_back(self, monkeypatch, caplog):
        """A KAS start kiro-cli refuses withdraws the fact and marks KAS unservable."""
        _started(monkeypatch)
        caplog.set_level(logging.INFO, logger=background_backend.__name__)
        assert _pick() == ACP_BACKEND_KAS
        backends.revoke_kiro_cli_offers_kas()
        backends.mark_backend_unservable(ACP_BACKEND_KAS, "kiro-cli refused its v3 engine")
        assert _pick() == ACP_BACKEND_KIRO
        assert _logged(caplog) == [_RUNS_ON_KAS, _NO_V3]


class TestTheSessionManager:
    def test_the_bg_runtime_spawns_on_kas_for_a_kiro_cli_pick(self, monkeypatch):
        _started(monkeypatch)
        mgr, _calls = _manager(ACP_BACKEND_KIRO)
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_KAS
        assert mgr._configured_bg_backend() == ACP_BACKEND_KAS
        assert mgr._bg_backend_override() == ACP_BACKEND_KAS

    def test_without_the_start_it_stays_on_kiro_cli(self):
        mgr, _calls = _manager(ACP_BACKEND_KIRO)
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_KIRO
        assert mgr._bg_backend_override() is None

    def test_a_degraded_floor_stays_on_kiro_cli(self, monkeypatch):
        _started(monkeypatch)
        mgr, _calls = _manager(ACP_BACKEND_KIRO, pick=False)
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_KIRO
        assert mgr._bg_backend_override() is None

    def test_the_bundle_setting_reaches_the_rule(self, monkeypatch):
        _started(monkeypatch)
        mgr, _calls = _manager(ACP_BACKEND_KIRO)
        mgr._cfg.agent.kas_bundle = True
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_KIRO
        assert mgr._bg_backend_override() is None

    @pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE])
    def test_no_override_where_the_background_runs_the_setting(self, monkeypatch, backend):
        _started(monkeypatch)
        mgr, _calls = _manager(backend)
        assert mgr._configured_bg_backend_raw() == backend
        assert mgr._bg_backend_override() is None

    def test_switching_the_chat_harness_moves_the_background_with_it(self, monkeypatch):
        """Kiro CLI -> Claude: the cached KAS runtime is no longer the configured one."""
        _started(monkeypatch)
        mgr, _calls = _manager(ACP_BACKEND_KIRO)
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_KAS
        mgr._cfg.agent.acp_backend = ACP_BACKEND_CLAUDE
        setattr(mgr._cfg.agent, KIRO_CLI_PICK_STORED_ATTR, False)
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_CLAUDE

    @pytest.mark.asyncio
    async def test_the_provider_backed_bg_entry_is_created_on_kas(self, monkeypatch):
        _started(monkeypatch)
        mgr, calls = _manager(ACP_BACKEND_KIRO)
        await mgr._background_runtime._ensure_background_single(
            start_priority=StartPriority.BACKGROUND
        )
        assert calls and calls[-1].get("backend_override") == ACP_BACKEND_KAS

    @pytest.mark.asyncio
    async def test_without_the_start_the_bg_entry_takes_the_factory_default(self):
        mgr, calls = _manager(ACP_BACKEND_KIRO)
        await mgr._background_runtime._ensure_background_single(
            start_priority=StartPriority.BACKGROUND
        )
        assert calls and "backend_override" not in calls[-1]
