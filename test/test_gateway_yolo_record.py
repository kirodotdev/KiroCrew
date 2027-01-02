"""The whole-gateway YOLO record is saved before the grant goes live.

An ad-hoc arm (Settings > Security's Whole gateway, the chat-mode route's ``yolo``,
Slack ``/yolo on`` and ``!yolo on``) reaches ``SafetyOverride._commit_activation``.
Its signed ``kept_grants.YOLO_RECORD`` is made durable first
(``kept_yolo.commit_grant``), so a restart keeps every grant the owner was told is
on; a record the disk refuses refuses the arm on every surface. The declared grant
(config, ``gateway --approval yolo``) never waits on the record.
"""

from __future__ import annotations

import threading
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

from kiro_crew import kept_grants, kept_yolo, platform_compat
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

        def _spy(source, *, permanent, ttl, at, install, current):
            def _install() -> bool:
                seen.append(_record())
                return install()

            return real(
                source, permanent=permanent, ttl=ttl, at=at, install=_install, current=current
            )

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

        def _spy(source, *, permanent, ttl, at, install, current):
            seen.append(at)
            return real(
                source, permanent=permanent, ttl=ttl, at=at, install=install, current=current
            )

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
        monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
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

    def test_the_sync_after_an_arm_leaves_the_record_it_saved(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        assert so.safety_override().activate("dashboard").active
        real_sync = kept_grants._sync_dir

        def _refused(*_a, **_k) -> None:
            raise OSError("refused")

        # The worker runs the syncs the arm queued once the directory sync fails.
        monkeypatch.setattr(kept_grants, "_sync_dir", _refused)
        while queued:
            queued.pop(0)()
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        assert _record() is not None
        _new_process()
        assert kept_yolo.restore_at_boot() is not None

    def test_a_refused_re_arm_leaves_the_earlier_grants_record_before_it_returns(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        permitted = safety_override_grant._yolo_policy_permitted_now
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        assert grant.activate("slack").active is False
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", permitted)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert kept is not None and kept.source == "dashboard"

    def test_a_refused_arms_record_is_off_the_disk_before_it_returns(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        record = armed / kept_grants.KEPT_GRANTS_LEAF / kept_grants.YOLO_RECORD
        synced_without_it: list[bool] = []
        real_sync = kept_grants._sync_dir

        def _sync(directory, **kwargs) -> None:
            real_sync(directory, **kwargs)
            synced_without_it.append(not record.exists())

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        assert so.safety_override().activate("dashboard").active is False
        # The unlink is durable only once the directory is synced after it.
        assert synced_without_it and synced_without_it[-1] is True

    def test_a_re_arm_a_newer_one_overtook_does_not_refuse_that_one(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        second_writing = threading.Event()
        first_done = threading.Event()
        results: dict[str, bool] = {}
        threads: list[threading.Thread] = []
        real_tmp = kept_grants._synced_tmp

        def _second() -> None:
            results["second"] = grant.activate("slack").active

        def _tmp(path: Path, text: str) -> Path:
            if threading.current_thread() in threads:
                second_writing.set()
                assert first_done.wait(30)
            elif not threads:
                # The second re-arm starts while the first one writes its record.
                threads.append(threading.Thread(target=_second))
                threads[0].start()
                assert second_writing.wait(30)
            return real_tmp(path, text)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        try:
            assert grant.activate("dashboard").active is False
        finally:
            first_done.set()
            threads[0].join(30)
        assert results == {"second": True}
        record = _record()
        assert record is not None and record["source"] == "slack"

    @pytest.mark.parametrize(
        ("refused", "restored"),
        [(1, "dashboard"), (99, None)],
        ids=["the-newer-ones-write-only", "every-write-from-there"],
    )
    def test_a_re_arm_overtaken_after_its_save_leaves_no_record_of_its_own(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch, refused: int, restored: str | None
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        real_tmp, real_sync = kept_grants._synced_tmp, kept_grants._sync_dir
        writes: list[str] = []
        overtaken: list[bool | None] = []

        def _tmp(path: Path, text: str) -> Path:
            writes.append(text)
            if 2 <= len(writes) < 2 + refused:
                raise OSError("disk refused")  # the newer re-arm's record, then any
            return real_tmp(path, text)

        def _sync(directory, *, best_effort):
            if not overtaken:
                # A newer re-arm comes once the first one's record is in place; its
                # own syncs pass straight through.
                overtaken.append(None)
                overtaken[0] = grant.activate("dashboard").active
            return real_sync(directory, best_effort=best_effort)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        assert grant.activate("slack").active is False
        assert overtaken == [False]
        monkeypatch.setattr(kept_grants, "_synced_tmp", real_tmp)
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert (kept.source if kept else None) == restored

    @pytest.mark.parametrize(
        ("restarted", "clamped"),
        [(False, False), (True, False), (False, True)],
        ids=["armed-here", "restored-at-boot", "after-a-deadline-change"],
    )
    def test_a_re_arm_a_full_disk_refuses_leaves_the_earlier_grants_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch, restarted: bool, clamped: bool
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        if restarted:
            # The record the boot restore wrote again, not the one the arm saved.
            _new_process()
            assert kept_yolo.restore_at_boot() is not None
            grant = so.safety_override()
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        if clamped:
            # A plain transition: the record holds the grant's terms from before it.
            grant.clamp_to_cap(600)
        real_tmp = kept_grants._synced_tmp

        def _refuse(_path: Path, _text: str) -> Path:
            raise OSError("disk full")

        monkeypatch.setattr(kept_grants, "_synced_tmp", _refuse)
        assert grant.activate("slack").active is False
        monkeypatch.setattr(kept_grants, "_synced_tmp", real_tmp)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert kept is not None and kept.source == "dashboard"

    def test_a_full_disk_re_arm_after_a_refused_one_leaves_the_earlier_grants_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        permitted = safety_override_grant._yolo_policy_permitted_now
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        # Refused once its record was saved: it puts the earlier grant's record back.
        assert grant.activate("slack").active is False
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", permitted)
        real_tmp = kept_grants._synced_tmp

        def _refuse(_path: Path, _text: str) -> Path:
            raise OSError("disk full")

        monkeypatch.setattr(kept_grants, "_synced_tmp", _refuse)
        assert grant.activate("slack").active is False
        monkeypatch.setattr(kept_grants, "_synced_tmp", real_tmp)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert kept is not None and kept.source == "dashboard"

    def test_a_rewrite_whose_sync_fails_keeps_the_record_a_refused_re_arm_put_back(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert so.safety_override().activate("dashboard").active
        _new_process()
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        assert kept_yolo.restore_at_boot() is not None  # queues the boot's rewrite
        grant = so.safety_override()
        real_tmp, real_sync = kept_grants._synced_tmp, kept_grants._sync_dir
        writes: list[str] = []
        overlapped: list[bool | None] = []

        def _tmp(path: Path, text: str) -> Path:
            writes.append(text)
            if len(writes) == 2:
                raise OSError("disk refused")  # the re-arm's own record
            return real_tmp(path, text)

        def _sync(directory, **kwargs) -> None:
            if overlapped:
                real_sync(directory, **kwargs)
                return
            # A re-arm comes once the rewrite is in place; its own syncs pass straight
            # through, then the rewrite's sync fails.
            overlapped.append(None)
            overlapped[0] = grant.activate("slack").active
            raise OSError("refused")

        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        # The worker runs the jobs queued so far; the process dies before any queued
        # while they run.
        for job in list(queued):
            job()
        assert overlapped == [False]
        monkeypatch.setattr(kept_grants, "_synced_tmp", real_tmp)
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert kept is not None and kept.source == "dashboard"

    def test_a_re_arm_overtaken_while_the_newer_one_writes_leaves_no_record_of_its_own(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        newer_writing, first_done = threading.Event(), threading.Event()
        threads: list[threading.Thread] = []
        real_tmp, real_sync = kept_grants._synced_tmp, kept_grants._sync_dir

        def _tmp(path: Path, text: str) -> Path:
            if threading.current_thread() in threads:
                newer_writing.set()
                assert first_done.wait(30)
            return real_tmp(path, text)

        def _sync(directory, **kwargs) -> None:
            real_sync(directory, **kwargs)
            if not threads:
                # A newer re-arm starts once the first one's record is durable, and is
                # still writing its own when the first one answers.
                threads.append(threading.Thread(target=grant.activate, args=("dashboard",)))
                threads[0].start()
                assert newer_writing.wait(30)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        try:
            assert grant.activate("slack").active is False
            record = _record()  # a crash here, before the newer one's record is in place
        finally:
            first_done.set()
            threads[0].join(30)
        assert record is None

    def test_a_re_arm_a_deadline_change_overtook_leaves_the_earlier_grants_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        real_sync = kept_grants._sync_dir
        moved: list[bool] = []

        def _sync(directory, **kwargs) -> None:
            real_sync(directory, **kwargs)
            if not moved:
                # A cap moves the earlier grant's deadline once the re-arm's record is
                # durable: a plain transition, whose sync only queues a rewrite.
                moved.append(True)
                grant.clamp_to_cap(600)

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        assert grant.activate("slack").active is False
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert kept is not None and kept.source == "dashboard"

    def test_a_refused_rewrite_keeps_the_record_the_worker_saved_meanwhile(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        real_tmp, real_sync = kept_grants._synced_tmp, kept_grants._sync_dir
        writes: list[str] = []
        moved: list[bool] = []

        def _sync(directory, **kwargs) -> None:
            real_sync(directory, **kwargs)
            if not moved:
                # A cap moves the earlier grant's deadline once the re-arm's record is
                # durable: a plain transition, whose sync only queues a rewrite.
                moved.append(True)
                grant.clamp_to_cap(600)

        def _tmp(path: Path, text: str) -> Path:
            writes.append(text)
            if len(writes) == 2:
                # The worker saves the live grant's record while the refused re-arm
                # writes its rewrite of it; the disk then refuses that rewrite.
                while queued:
                    queued.pop(0)()
                raise OSError("disk refused")
            return real_tmp(path, text)

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        assert grant.activate("slack").active is False
        monkeypatch.setattr(kept_grants, "_synced_tmp", real_tmp)
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        _new_process()
        kept = kept_yolo.restore_at_boot()
        assert kept is not None and kept.source == "dashboard"

    def test_a_re_arm_an_off_overtook_is_refused_once_the_removal_is_synced(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        record = armed / kept_grants.KEPT_GRANTS_LEAF / kept_grants.YOLO_RECORD
        synced_without_it: list[bool] = []
        real_sync = kept_grants._sync_dir

        def _sync(directory, **kwargs) -> None:
            real_sync(directory, **kwargs)
            synced_without_it.append(not record.exists())
            if len(synced_without_it) == 1:
                # An Off comes once the re-arm's record is durable: a plain unlink.
                grant.deactivate("dashboard")

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        assert grant.activate("slack").active is False
        # The unlink is durable only once the directory is synced after it.
        assert synced_without_it[-1] is True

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
