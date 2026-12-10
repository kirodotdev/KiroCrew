"""The harness ``kirocrew-lite`` background turns run on: chats' own, unless a policy moves it.

``kiro_crew.background_backend`` is an edition hook. With no policy registered (the
public core registers none) every background turn follows ``agent.acp_backend`` as
loaded, exactly as chats do. A registered policy's answer counts only when the
selection gate would start that backend here.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import background_backend
from kiro_crew.agent_sdk import backends
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority

_POLICY = "test-policy"


@pytest.fixture
def kas_selectable(_floor_monkeypatch):
    monkeypatch = _floor_monkeypatch
    monkeypatch.setattr(
        backends, "_baseline", {ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE}
    )
    monkeypatch.setattr(
        backends, "_selectable", {ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE}
    )
    monkeypatch.setattr(backends, "_host_unservable", {})


def _started(monkeypatch) -> None:
    """The gateway's KAS floor recorded one v3 start kiro-cli did not refuse."""
    monkeypatch.setattr(backends, "_kiro_cli_kas_started", True)
    monkeypatch.setattr(backends, "_kiro_cli_offers_kas", True)


def _load(tmp_path: Path, agent: dict) -> KiroCrewConfig:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        return KiroCrewConfig.load()


def _manager(cfg: KiroCrewConfig) -> tuple[SessionManager, list[dict]]:
    calls: list[dict] = []

    def factory(*args: object, **kwargs: object) -> MagicMock:
        calls.append(dict(kwargs))
        provider = MagicMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        return provider

    return SessionManager(cfg, provider_factory=factory), calls


def _logged(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == background_backend.__name__]


def _kas_for_kiro_cli(configured: str, _agent: object) -> str | None:
    return ACP_BACKEND_KAS if configured == ACP_BACKEND_KIRO else None


class TestTheDefault:
    """No policy registered: background turns follow chats, as before."""

    @pytest.mark.parametrize("started", [True, False])
    @pytest.mark.parametrize("stored", [{"acp_backend": "kiro"}, {"acp_backend": "claude"}, {}])
    def test_background_follows_the_loaded_chat_backend(
        self, monkeypatch, tmp_path, kas_selectable, started, stored
    ):
        if started:
            _started(monkeypatch)
        cfg = _load(tmp_path, stored)
        mgr, _calls = _manager(cfg)
        assert background_backend.registered_background_backend_policies() == ()
        assert mgr._configured_bg_backend_raw() == cfg.agent.acp_backend
        assert mgr._bg_backend_override() is None

    def test_a_kiro_cli_pick_already_runs_on_kas_once_v3_started(
        self, monkeypatch, tmp_path, kas_selectable
    ):
        """On this build chats and background move together; nothing here moves them."""
        _started(monkeypatch)
        cfg = _load(tmp_path, {"acp_backend": "kiro"})
        assert cfg.agent.acp_backend == ACP_BACKEND_KAS
        assert _manager(cfg)[0]._configured_bg_backend_raw() == ACP_BACKEND_KAS

    @pytest.mark.asyncio
    async def test_the_bg_entry_is_created_as_before(self, tmp_path, kas_selectable):
        mgr, calls = _manager(_load(tmp_path, {"acp_backend": "kiro"}))
        await mgr._background_runtime._ensure_background_single(
            start_priority=StartPriority.BACKGROUND
        )
        assert calls and "backend_override" not in calls[-1]


class TestARegisteredPolicy:
    """A build whose chats stay on Kiro CLI moves only its background turns."""

    @pytest.fixture(autouse=True)
    def _chats_stay_on_kiro_cli(self, _floor_monkeypatch, kas_selectable):
        _started(_floor_monkeypatch)
        _floor_monkeypatch.setattr(backends, "KIRO_SELECTION_BACKEND", ACP_BACKEND_KIRO)

    def test_the_seam_reaches_a_real_load(self, tmp_path):
        background_backend.register_background_backend_policy(_POLICY, _kas_for_kiro_cli)
        cfg = _load(tmp_path, {"acp_backend": "kiro"})
        mgr, _calls = _manager(cfg)
        assert cfg.agent.acp_backend == ACP_BACKEND_KIRO
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_KAS
        assert mgr._configured_bg_backend() == ACP_BACKEND_KAS
        assert mgr._bg_backend_override() == ACP_BACKEND_KAS

    @pytest.mark.asyncio
    async def test_the_bg_entry_is_created_on_the_policy_backend(self, tmp_path):
        background_backend.register_background_backend_policy(_POLICY, _kas_for_kiro_cli)
        mgr, calls = _manager(_load(tmp_path, {"acp_backend": "kiro"}))
        await mgr._background_runtime._ensure_background_single(
            start_priority=StartPriority.BACKGROUND
        )
        assert calls and calls[-1].get("backend_override") == ACP_BACKEND_KAS

    def test_a_none_answer_leaves_the_turn_with_chats(self, tmp_path):
        background_backend.register_background_backend_policy(_POLICY, _kas_for_kiro_cli)
        mgr, _calls = _manager(_load(tmp_path, {"acp_backend": "claude"}))
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_CLAUDE
        assert mgr._bg_backend_override() is None

    def test_the_first_answer_decides(self, tmp_path):
        background_backend.register_background_backend_policy("none", lambda _c, _a: None)
        background_backend.register_background_backend_policy("kas", lambda _c, _a: "kas")
        background_backend.register_background_backend_policy("kiro", lambda _c, _a: "")
        cfg = _load(tmp_path, {"acp_backend": "kiro"})
        assert _manager(cfg)[0]._configured_bg_backend_raw() == ACP_BACKEND_KAS

    def test_unregistering_restores_the_default(self, tmp_path):
        background_backend.register_background_backend_policy(_POLICY, _kas_for_kiro_cli)
        background_backend.unregister_background_backend_policy(_POLICY)
        cfg = _load(tmp_path, {"acp_backend": "kiro"})
        assert _manager(cfg)[0]._configured_bg_backend_raw() == ACP_BACKEND_KIRO


@pytest.mark.usefixtures("kas_selectable")
class TestAnUnusableAnswer:
    """The gate's answer wins: a policy can never start a harness it would refuse."""

    @pytest.mark.parametrize("answer", ["codex", "no-such-harness", 7])
    def test_an_answer_the_gate_would_refuse_keeps_chats(self, tmp_path, caplog, answer):
        background_backend.register_background_backend_policy(_POLICY, lambda _c, _a: answer)
        caplog.set_level(logging.WARNING, logger=background_backend.__name__)
        cfg = _load(tmp_path, {"acp_backend": "claude"})
        mgr, _calls = _manager(cfg)
        for _ in range(3):
            assert mgr._configured_bg_backend_raw() == ACP_BACKEND_CLAUDE
            assert mgr._bg_backend_override() is None
        assert len(_logged(caplog)) == 1
        assert "cannot run here" in _logged(caplog)[0]

    def test_an_answer_off_the_shared_runtime_side_keeps_chats(self, tmp_path, caplog):
        """Task steps, the boot start and the cold probe choose their path by the
        shared-runtime set, so a policy may not move background work across it."""
        background_backend.register_background_backend_policy(_POLICY, lambda _c, _a: "kas")
        caplog.set_level(logging.WARNING, logger=background_backend.__name__)
        mgr, _calls = _manager(_load(tmp_path, {"acp_backend": "claude"}))
        assert mgr._configured_bg_backend_raw() == ACP_BACKEND_CLAUDE
        assert mgr._bg_backend_supports_runtime() is False
        assert "cannot run here" in _logged(caplog)[0]

    def test_a_policy_that_raises_keeps_chats(self, tmp_path, caplog):
        def boom(_c: str, _a: object) -> str:
            raise RuntimeError("boom")

        background_backend.register_background_backend_policy(_POLICY, boom)
        caplog.set_level(logging.WARNING, logger=background_backend.__name__)
        mgr, _calls = _manager(_load(tmp_path, {"acp_backend": "claude"}))
        for _ in range(3):
            assert mgr._configured_bg_backend_raw() == ACP_BACKEND_CLAUDE
        assert len(_logged(caplog)) == 1
        assert "raised" in _logged(caplog)[0]

    @pytest.mark.parametrize("name", ["", None])
    def test_a_policy_needs_a_name(self, name):
        with pytest.raises(ValueError):
            background_backend.register_background_backend_policy(name, _kas_for_kiro_cli)

    def test_a_policy_must_be_callable(self):
        with pytest.raises(TypeError):
            background_backend.register_background_backend_policy(_POLICY, "kas")  # type: ignore[arg-type]


def _recycling_manager() -> tuple[SessionManager, list[dict]]:
    """A manager whose providers report a full context, so every recycle replaces one."""
    calls: list[dict] = []
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KIRO

    def factory(*args: object, **kwargs: object) -> AsyncMock:
        calls.append(dict(kwargs))
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        m.context_usage_pct = lambda: 99.0
        m.context_usage_unknown = lambda: False
        m.context_window_tokens = lambda: 0
        m.has_active_turn = lambda: False
        m.runtime_info = lambda: (None, None)
        m.sandbox_mode = cfg.agent.sandbox
        m.client._pid = None
        return m

    return SessionManager(cfg, provider_factory=factory), calls


@pytest.mark.usefixtures("kas_selectable")
class TestTheBackendLastsTheSession:
    """A recycle keeps the backend the background entry was created on."""

    @pytest.mark.asyncio
    async def test_the_bg_entry_records_and_recycles_on_the_policy_backend(self):
        background_backend.register_background_backend_policy(_POLICY, _kas_for_kiro_cli)
        mgr, calls = _recycling_manager()
        await mgr._background_runtime._ensure_background_single(
            start_priority=StartPriority.BACKGROUND
        )
        assert mgr._sessions["_bg"].backend_override == ACP_BACKEND_KAS
        await mgr.recycle_background()
        assert len(calls) == 2
        assert calls[-1].get("backend_override") == ACP_BACKEND_KAS
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_without_a_policy_the_recycle_is_as_before(self):
        mgr, calls = _recycling_manager()
        await mgr._background_runtime._ensure_background_single(
            start_priority=StartPriority.BACKGROUND
        )
        assert mgr._sessions["_bg"].backend_override is None
        await mgr.recycle_background()
        assert len(calls) == 2
        assert "backend_override" not in calls[-1]
        await mgr.close_all()
