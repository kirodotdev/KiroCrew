"""The whole-gateway YOLO record is saved before the grant goes live.

An ad-hoc arm (Settings > Security's Whole gateway, the chat-mode route's ``yolo``,
Slack ``/yolo on`` and ``!yolo on``) reaches ``SafetyOverride._commit_activation``.
Its signed ``kept_grants.YOLO_RECORD`` is made durable first
(``kept_yolo.commit_grant``), so a restart keeps every grant the owner was told is
on; a record the disk refuses refuses the arm on every surface. The declared grant
(config, ``gateway --approval yolo``) never waits on the record.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from slack_handler_coverage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _clean_handler_state,
    _texts,
    owner_fixture,
    sessions_fixture,
    slack_fixture,
)
from test_chat_yolo import _new_process, home  # noqa: F401 -- home is a fixture

from kiro_crew import kept_grants, kept_yolo
from kiro_crew import safety_override as so
from kiro_crew import safety_override_grant
from kiro_crew.dashboard import chat_yolo, mode_scope
from kiro_crew.dashboard.chat_handlers import api_chat_mode
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.slack import events_slash
from kiro_crew.slack import handler as h
from kiro_crew.testing.clock import ManualClock


def _record() -> dict | None:
    return kept_grants.read_record(kept_grants.YOLO_RECORD, "yolo")


@pytest.fixture
def armed(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    """A booted gateway whose policy permits ``yolo``: arms now write the record."""
    monkeypatch.setattr(so, "_yolo_policy_permitted", True)
    monkeypatch.setattr(so, "_yolo_policy_resolved", True)
    kept_yolo.restore_at_boot()
    return home


@pytest.fixture
def refused_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every kept-record write fails, as on a full or read-only disk."""

    def _refuse(_path: Path, _text: str) -> Path:
        raise OSError("disk refused")

    monkeypatch.setattr(kept_grants, "_synced_tmp", _refuse)


class TestTheSeam:
    def test_the_record_is_on_disk_before_the_grant_is_live(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        seen: list[dict | None] = []
        grant = so.safety_override()
        real = kept_yolo.commit_grant

        def _spy(source, *, permanent, ttl, at, install):
            def _install() -> bool:
                seen.append(_record())
                return install()

            return real(source, permanent=permanent, ttl=ttl, at=at, install=_install)

        monkeypatch.setattr(kept_yolo, "commit_grant", _spy)
        assert grant.activate("dashboard").active
        # Saved before it went in, with no queued sync run yet.
        assert seen and seen[0] is not None and seen[0]["scope"] == "gateway"
        assert _record() is not None and queued

    def test_a_record_the_disk_refuses_refuses_the_arm(
        self, armed: Path, refused_disk: None
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active is False
        assert grant.has_grant() is False
        assert _record() is None

    def test_an_off_while_the_record_is_written_refuses_the_arm(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        real = kept_grants._synced_tmp

        def _off_then_write(path: Path, text: str) -> Path:
            grant.deactivate("dashboard")  # a newer Off from another surface
            return real(path, text)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _off_then_write)
        assert grant.activate("dashboard").active is False
        assert grant.has_grant() is False
        assert _record() is None

    def test_a_grant_refused_after_its_record_was_saved_leaves_no_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A deny installed between the record's save and the grant going in.
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        grant = so.safety_override()
        assert grant.activate("dashboard").active is False
        assert _record() is None
        _new_process()
        assert kept_yolo.restore_at_boot() is None

    def test_a_sync_queued_before_the_arm_does_not_remove_its_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        kept_yolo.request_sync()  # queued from state with no grant
        stale = list(queued)
        real_sync = kept_grants._sync_dir

        def _sync_then_worker(directory, *, best_effort):
            # The worker runs the earlier job after the rename, before the arm.
            while stale:
                stale.pop()()
            return real_sync(directory, best_effort=best_effort)

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync_then_worker)
        assert so.safety_override().activate("dashboard").active
        assert _record() is not None

    def test_the_record_keeps_the_deadline_the_grant_got(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[float] = []
        real = kept_yolo.commit_grant

        def _spy(source, *, permanent, ttl, at, install):
            seen.append(at)
            return real(source, permanent=permanent, ttl=ttl, at=at, install=install)

        monkeypatch.setattr(kept_yolo, "commit_grant", _spy)
        result = so.safety_override().activate("dashboard")
        assert result.active
        assert seen == [datetime.fromisoformat(result.activated_at_iso).timestamp()]

    def test_a_refused_re_arm_keeps_the_earlier_grants_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        # The verdict is masked for a moment while a ceiling refresh resolves.
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        assert grant.activate("slack").active is False
        assert grant.has_grant() is True
        record = _record()
        assert record is not None and record["source"] == "dashboard"

    def test_a_record_the_disk_refuses_is_audited_as_denied(
        self, armed: Path, refused_disk: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        events: list[dict] = []
        real_log = grant._log_sel

        def _log(**kwargs):
            events.append(kwargs)
            return real_log(**kwargs)

        monkeypatch.setattr(grant, "_log_sel", _log)
        assert grant.activate("dashboard").active is False
        trail = [(e["outcome"], e["resources"]) for e in events]
        assert [outcome for outcome, _ in trail] == ["enabled", "denied"]
        assert trail[1][1] == "source:dashboard, scope:session, reason:kept_record_not_saved"

    def test_a_cap_that_shortens_the_saved_grant_refuses_the_arm(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        caps = iter([0])  # no cap when the arm starts, then 60 s once it saved

        monkeypatch.setattr(grant, "_bounded_cap", lambda: next(caps, 60))
        assert grant.activate("dashboard").active is False
        assert grant.has_grant() is False
        assert _record() is None

    def test_a_save_that_outlasts_the_grant_arms_nothing(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = ManualClock(start=1_000_000.0, monotonic_start=500.0)
        clock.install(monkeypatch, safety_override_grant)
        real_sync = kept_grants._sync_dir

        def _slow_sync(directory, *, best_effort):
            clock.advance(5)
            return real_sync(directory, best_effort=best_effort)

        monkeypatch.setattr(kept_grants, "_sync_dir", _slow_sync)
        grant = so.safety_override()
        result = grant.activate("dashboard", ttl=2)  # flake-ok: ManualClock, no real time
        assert result.active is False
        assert grant.has_grant() is False
        assert _record() is None

    @pytest.mark.parametrize("source", ["config", "cli"])
    def test_a_declared_grant_arms_on_a_disk_that_refuses(
        self, armed: Path, refused_disk: None, source: str
    ) -> None:
        assert so.safety_override().activate_declared(source).active

    def test_an_arm_the_owner_was_told_is_on_comes_back_after_a_restart(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The sync queued after the arm never runs: the process dies first.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        assert so.safety_override().activate("dashboard").active
        _new_process()
        monkeypatch.setattr(so, "_enqueue_job", lambda job: job())
        assert kept_yolo.restore_at_boot() is not None
        assert so.safety_override().is_active()

    def test_an_arm_before_the_boot_restore_waits_on_no_record(
        self, home: Path, refused_disk: None  # noqa: F811
    ) -> None:
        # Nothing is recorded before the boot has read the previous record.
        assert so.safety_override().activate("dashboard").active


class TestEverySurfaceRefuses:
    @pytest.mark.asyncio
    async def test_settings_whole_gateway(
        self, armed: Path, refused_disk: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: armed)
        state = _make_state(armed)
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY) == (
            "activation_refused"
        )
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_the_chat_mode_route(
        self, armed: Path, refused_disk: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: armed)
        # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        state = _make_state(armed)
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.owner_id = ""
        state.get_or_create_slot("owner-1", origin=SlotOrigin.USER)

        @web.middleware
        async def _owner(request: web.Request, handler):
            request["app"] = ""
            request["user"] = "local-app"
            return await handler(request)

        app = web.Application(middlewares=[_owner])
        app["state"] = state
        app.router.add_post("/api/chat/mode", api_chat_mode)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "yolo"})
            assert resp.status == 503
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_slack_slash_yolo_on(self, armed: Path, refused_disk: None) -> None:
        respond = AsyncMock()
        orch = SimpleNamespace(slack_command="kirocrew", dashboard_state=None)
        with patch("kiro_crew.slack.events.is_owner", return_value=True):
            await events_slash._handle_yolo(orch, "U1", "on", respond)
        assert respond.call_args[0][0] == so.ARM_REFUSED_TEXT
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_slack_bang_yolo_on(
        self, armed: Path, refused_disk: None, slack, sessions, owner
    ) -> None:
        await h._handle_slash_command(
            "!yolo on", slack, sessions, "C1", "t1", "msg1", "t1", "U1", None
        )
        assert so.ARM_REFUSED_TEXT in _texts(slack)
        assert so.safety_override().has_grant() is False
