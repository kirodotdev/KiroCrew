"""Security modes v2 under the LTS governance baseline (RFC crew-lts-edition D3, D9).

The LTS baseline ``approval_modes`` row permits ``normal``, ``trust`` and
``trust_reads`` and leaves ``yolo`` out, and with no ``yolo_max_seconds`` an LTS
build caps every auto-approve grant at 1800 seconds. These cases install a real
ceiling on an LTS edition and check the surfaces this redesign adds: both YOLO
scopes, the per-chat grant, the All chats pills, the stored start mode and the
per-chat timer.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_chat_yolo import SESSION, home  # noqa: F401 -- home is a fixture

from kiro_crew import approval_mode_policy as amp
from kiro_crew import safety_override as so
from kiro_crew import safety_override_grant as sog
from kiro_crew.dashboard import chat_default_mode, chat_yolo, mode_scope
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.governance import parse_policy

#: A policy that permits YOLO on LTS and says nothing about how long it lasts.
YOLO_ALLOWED = {"approval_modes": {"mode": "allow", "allow": ["normal", "trust", "yolo"]}}
#: A policy that leaves only Normal.
NORMAL_ONLY = {"approval_modes": {"mode": "allow", "allow": ["normal"]}}


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    ctx_mod.reset_context()
    so.reset_singleton()
    amp.reset_state()
    yield
    so.reset_singleton()
    gp.reset_store()
    ctx_mod.reset_context()
    amp.reset_state()


@pytest.fixture
def lts(monkeypatch: pytest.MonkeyPatch):
    """Install *controls* as the policy, then read every verdict again as an LTS build."""

    def _install(**controls: object) -> None:
        from kiro_crew.config.loader import KiroCrewConfig

        base = build_default_context(KiroCrewConfig.load())
        ceiling = parse_policy({"version": 1, "boot": {"fail_closed": True}, **controls})
        ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        amp.reset_state()
        sog._push_yolo_policy()

    return _install


def _app() -> web.Application:
    @web.middleware
    async def _owner(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(_slots={})
    app.router.add_post("/api/chat/all-chats-mode", mode_scope.api_all_chats_mode)
    return app


class TestYoloIsOffOnLts:
    def test_the_baseline_denies_yolo_and_the_picker_hides_it(
        self, lts, home: Path  # noqa: F811
    ) -> None:
        lts()
        assert so.yolo_policy_permits() is False
        assert "yolo" in so.cached_disabled_approval_modes()

    @pytest.mark.asyncio
    async def test_both_scopes_are_refused(self, lts, home: Path) -> None:  # noqa: F811
        lts()
        for scope in (chat_yolo.SCOPE_GATEWAY, chat_yolo.SCOPE_CHAT):
            assert await mode_scope.set_yolo_scope(SimpleNamespace(), scope) == (
                "mode_disabled_by_policy"
            )
        assert not so.safety_override().has_grant()

    def test_a_chat_cannot_arm_its_own_yolo(self, lts, home: Path) -> None:  # noqa: F811
        lts()
        chat_yolo.set_available(True)
        assert chat_yolo.per_chat_available() is False
        assert chat_yolo.arm(SESSION, "chat-1") is False
        assert chat_yolo.live(SESSION) is False

    def test_a_policy_that_permits_yolo_lets_a_chat_arm_it(
        self, lts, home: Path  # noqa: F811
    ) -> None:
        lts(**YOLO_ALLOWED)
        chat_yolo.restore_at_boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1") is True


class TestAllChatsFollowsThePolicy:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["trust", "trust_reads"])
    async def test_a_denied_mode_is_refused_and_hidden(self, lts, mode: str) -> None:
        lts(**NORMAL_ONLY)
        assert mode in so.cached_disabled_approval_modes()
        async with TestClient(TestServer(_app())) as client:
            resp = await client.post("/api/chat/all-chats-mode", json={"mode": mode})
            assert resp.status == 403
            assert (await resp.json())["code"] == "mode_disabled_by_policy"

    @pytest.mark.asyncio
    async def test_a_stored_trust_default_is_not_honoured(
        self, lts, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lts(**NORMAL_ONLY)
        seeded = MagicMock()
        monkeypatch.setattr(chat_default_mode, "_owner_browser_request", lambda _r: True)
        monkeypatch.setattr(
            "kiro_crew.dashboard.instance_pane_marker.relayed_by_pane", lambda _r: False
        )
        monkeypatch.setattr(
            "kiro_crew.dashboard.crewmate_approval.crewmate_name_for", lambda *_a: None
        )
        monkeypatch.setattr("kiro_crew.dashboard.slot_approval_seed.seed_slot_approval", seeded)
        slot = SimpleNamespace(key="chat-1")
        state = SimpleNamespace(_slots={"chat-1": slot})
        cfg = SimpleNamespace(dashboard=SimpleNamespace(default_approval_mode="trust"))
        refused = await chat_default_mode.seed_new_chat(state, MagicMock(), slot, cfg, None)
        assert refused == "policy"
        seeded.assert_not_called()


class TestThePerChatTimer:
    def _configured(self, monkeypatch: pytest.MonkeyPatch, label: str) -> None:
        cfg = SimpleNamespace(agent=SimpleNamespace(yolo_duration=label))
        monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: cfg)

    def test_until_shutdown_is_held_to_the_lts_cap(
        self, lts, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lts(**YOLO_ALLOWED)
        self._configured(monkeypatch, "until_shutdown")
        assert chat_yolo._ttl() == (1800, False)

    def test_yolo_max_seconds_holds_a_timed_choice(
        self, lts, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lts(**YOLO_ALLOWED, yolo_max_seconds=600)
        self._configured(monkeypatch, "6h")
        assert chat_yolo._ttl() == (600, False)

    def test_a_live_grant_ends_at_its_activation_plus_the_cap(self, lts) -> None:
        lts(**YOLO_ALLOWED, yolo_max_seconds=600)
        grant = chat_yolo.ChatGrant(SESSION, "chat-1", 1000.0, 1000.0 + 6 * 3600, 0.0)
        assert chat_yolo._deadline(grant) == 1600.0
        forever = chat_yolo.ChatGrant(SESSION, "chat-1", 1000.0, 0.0, 0.0)
        assert chat_yolo._deadline(forever) == 1600.0
