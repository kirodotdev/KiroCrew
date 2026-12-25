"""Per-chat YOLO (``dashboard.chat_yolo``) and the one mode resolver (``effective_mode``).

Pins the rules: YOLO per chat reaches only its own chat
(its sub-agents and background turns too, never a cron or a channel), each chat
has its own timer from ``agent.yolo_duration``, the policy masks every grant, a resolved
policy deny ends them, a
restart keeps them with their wall-clock expiry, a stop the user chose clears
them, and an old picker YOLO becomes Trust on all chats.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import kept_grants, kept_yolo, platform_compat
from kiro_crew import safety_override as so
from kiro_crew.dashboard import chat_yolo, effective_mode, token_secret, yolo_migration
from kiro_crew.dashboard.state_parts import dashboard_services
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

SESSION = "dashboard:chat-1-a"
OTHER = "dashboard:chat-2-b"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(so, "_breadcrumb_path", lambda: tmp_path / "last_grant.json")
    monkeypatch.setattr(so, "_enqueue_job", lambda job: job())
    monkeypatch.setattr(so, "sel", MagicMock())
    monkeypatch.setattr(so, "resolve_configured_duration", lambda: (3600, False))
    _new_process()
    yield tmp_path
    _new_process()


def _new_process() -> None:
    kept_grants._reset_for_tests()
    kept_yolo._reset_for_tests()
    chat_yolo._reset_for_tests()
    yolo_migration._reset_for_tests()
    so.reset_singleton()


def _boot() -> int:
    return chat_yolo.restore_at_boot()


def _slot(session_key: str, **flags) -> SimpleNamespace:
    """A chat the owner drives, addressed by *session_key*."""
    base = dict(
        key=session_key.split(":", 1)[1],
        linked_session_key="",
        running=False,
        _app="",
        _origin="",
        _slack_linked=False,
        _trust=False,
        _trust_reads=False,
        _trust_scope="",
        _trust_owner_set=False,
        _mode_own_pick=False,
    )
    base.update(flags)
    return SimpleNamespace(**base)


@pytest.fixture
def sessions_of(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import chat_utils

    monkeypatch.setattr(chat_utils, "effective_session_key", lambda slot: f"dashboard:{slot.key}")


class TestPerChatYolo:
    def test_nothing_arms_until_settings_offers_it(self, home: Path) -> None:
        _boot()
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF
        assert chat_yolo.arm(SESSION, "chat-1-a") is False
        chat_yolo.set_available(True)
        assert chat_yolo.scope() == chat_yolo.SCOPE_CHAT
        assert chat_yolo.arm(SESSION, "chat-1-a") is True
        assert chat_yolo.live(SESSION) and not chat_yolo.live(OTHER)

    def test_each_chat_has_its_own_timer(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _boot()
        chat_yolo.set_available(True)
        now = [1_000_000.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
        assert chat_yolo.arm(SESSION, "chat-1-a")
        now[0] += 1800
        assert chat_yolo.arm(OTHER, "chat-2-b")
        now[0] += 1801  # the first chat's hour is over, the second's is not
        assert not chat_yolo.live(SESSION)
        assert chat_yolo.live(OTHER)

    def test_a_chat_grant_ends_when_the_host_sleeps_past_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A host suspend stops ``time.monotonic()``; the chat's hour still ends on time."""
        _boot()
        chat_yolo.set_available(True)
        wall, awake, asleep = [1_000_000.0], [500.0], [0.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: wall[0], monotonic=lambda: awake[0])
        )
        # raising=False: a build without the deadline clock has no name to replace.
        monkeypatch.setattr(
            platform_compat, "deadline_now", lambda: awake[0] + asleep[0], raising=False
        )
        assert chat_yolo.arm(SESSION, "chat-1-a")
        wall[0] += 7200
        asleep[0] += 7200
        assert not chat_yolo.live(SESSION)

    def test_a_wall_clock_moved_back_does_not_extend_a_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        wall, mono = [1_000_000.0], [50.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: wall[0], monotonic=lambda: mono[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: mono[0])
        assert chat_yolo.arm(SESSION, "chat-1-a")
        # An hour passes, and the wall clock is set back by a day meanwhile.
        mono[0] += 3601
        wall[0] -= 86400
        assert not chat_yolo.live(SESSION)

    @pytest.mark.asyncio
    async def test_a_sub_agent_takes_no_inherited_auto_once_the_grant_lapsed(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.tool_permission import ParentPolicyAuto

        _boot()
        chat_yolo.set_available(True)
        wall, mono = [1_000_000.0], [50.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: wall[0], monotonic=lambda: mono[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: mono[0])
        assert chat_yolo.arm(SESSION, "chat-1-a")
        grant = ParentPolicyAuto("auto", None, trust_gated=True, session=SESSION)
        assert await grant.offer(MagicMock()) is not None
        # The hour ends before any sweep or re-derive: the stored "auto" is stale.
        mono[0] += 3601
        assert await grant.offer(MagicMock()) is None
        # Once the session policies are re-derived, the stored policy decides again.
        chat_yolo.mark_synced(chat_yolo.take_unsynced())
        assert chat_yolo.ended_unsynced(SESSION) is False

    @pytest.mark.asyncio
    async def test_the_sub_agent_tools_setting_is_not_ended_by_a_lapsed_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.tool_permission import ParentPolicyAuto

        _boot()
        chat_yolo.set_available(True)
        mono = [50.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: 1_000_000.0, monotonic=lambda: mono[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: mono[0])
        assert chat_yolo.arm(SESSION, "chat-1-a")
        mono[0] += 3601
        # ``auto_approve_subagent_tools`` (not trust-gated) is its own grant.
        grant = ParentPolicyAuto("auto", None, trust_gated=False, session=SESSION)
        assert await grant.offer(MagicMock()) is not None

    def test_a_restore_counts_the_time_earlier_rows_took(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mono = [50.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: 1000.0, monotonic=lambda: mono[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: mono[0])
        row = chat_yolo.ChatGrant(SESSION, "chat-1-a", 900.0, 1005.0)
        kept = chat_yolo._restored(row, 1000.0, 50.0)
        assert kept is not None
        # Ten seconds pass after the restore sampled its clocks: the 5 s left are gone.
        mono[0] += 10
        assert chat_yolo._now_for(kept) >= kept.expires_at

    def test_a_policy_deny_masks_every_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: False)
        assert not chat_yolo.live(SESSION)
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF

    def test_turning_it_off_in_settings_ends_every_chat(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        chat_yolo.set_available(False)
        assert not chat_yolo.live(SESSION)

    def test_the_gateway_grant_outranks_it(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert so.safety_override().activate("dashboard").active
        assert chat_yolo.scope() == chat_yolo.SCOPE_GATEWAY
        assert chat_yolo.arm(SESSION, "chat-1-a") is False


class TestARestartKeepsIt:
    def test_a_restart_keeps_each_chat_with_its_expiry(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        left = chat_yolo.remaining_secs(SESSION)

        _new_process()
        assert _boot() == 1
        assert chat_yolo.scope() == chat_yolo.SCOPE_CHAT
        assert chat_yolo.live(SESSION)
        # Never longer than it had: the same wall-clock deadline.
        assert chat_yolo.remaining_secs(SESSION) <= left

    def test_a_user_stop_clears_it(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        assert kept_grants.mark_user_stop("cli")

        _new_process()
        assert _boot() == 0
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF
        assert not chat_yolo.live(SESSION)

    def test_an_expired_grant_does_not_come_back(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        later = chat_yolo.grants()[0].expires_at + 1
        _new_process()
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: later, monotonic=lambda: later)
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: later)
        assert _boot() == 0
        # Per chat stays offered; only the chat's grant is gone.
        assert chat_yolo.scope() == chat_yolo.SCOPE_CHAT


@pytest.mark.usefixtures("sessions_of")
class TestItReachesOnlyItsChat:
    def _state(self) -> SimpleNamespace:
        state = SimpleNamespace()
        state.is_yolo_active = lambda: dashboard_services.is_yolo_active(state)
        state.yolo_reaches = lambda slot, channel_origin=False: dashboard_services.yolo_reaches(
            state, slot, channel_origin=channel_origin
        )
        return state

    def test_its_own_chat_and_no_other(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        state = self._state()
        assert state.is_yolo_active()
        assert state.yolo_reaches(_slot(SESSION))
        # A chat mirrored to a Slack thread is still the owner's.
        assert state.yolo_reaches(_slot(SESSION, _slack_linked=True))
        assert not state.yolo_reaches(_slot(OTHER))

    def test_a_mirrored_chats_own_yolo_shows_its_time_left(self, home: Path) -> None:
        """It reaches the chat, so the chat's payload says it is on."""
        from kiro_crew.dashboard.slot_projection import chat_yolo_remaining

        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo_remaining(_slot(SESSION, _slack_linked=True)) > 0
        assert chat_yolo_remaining(_slot(SESSION, _origin="cron")) == 0

    @pytest.mark.parametrize(
        "flags",
        [
            {"_origin": "cron"},
            {"_app": "some-app"},
            {"linked_session_key": "slack:C1:123"},
            {"_turn_channel_origin": True},
        ],
    )
    def test_never_a_cron_app_or_channel_turn(self, home: Path, flags: dict) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        assert not self._state().yolo_reaches(_slot(SESSION, **flags))

    def test_a_turn_that_does_not_follow_the_chats_mode_keeps_asking(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        # A running turn the owner did not send and whose opener does not follow
        # the chat's mode (a card's, an app's, a Shared Crew teammate's): no reach.
        slot = _slot(SESSION, running=True, _turn_owner_sent=False, _turn_mode_opener=False)
        assert not self._state().yolo_reaches(slot)
        # A turn that follows the chat's mode (a cron delivery, a conductor's send, a
        # loop, a sub-agent completion) is reached.
        slot = _slot(SESSION, running=True, _turn_owner_sent=False, _turn_mode_opener=True)
        assert self._state().yolo_reaches(slot)


@pytest.mark.usefixtures("sessions_of")
class TestTheResolver:
    def _state(self) -> SimpleNamespace:
        state = SimpleNamespace(_slots={}, sessions=None)
        state.is_yolo_active = lambda: dashboard_services.is_yolo_active(state)
        state.yolo_reaches = lambda slot, channel_origin=False: dashboard_services.yolo_reaches(
            state, slot, channel_origin=channel_origin
        )
        return state

    def test_the_order_is_yolo_trust_reads_normal(self, home: Path) -> None:
        _boot()
        state = self._state()
        slot = _slot(SESSION, _trust=True, _trust_owner_set=True, _mode_own_pick=True)
        mode = effective_mode.effective_chat_mode(state, slot)
        assert mode == effective_mode.EffectiveMode("trust", owner_set=True, own_pick=True)
        chat_yolo.set_available(True)
        chat_yolo.arm(SESSION, "chat-1-a")
        mode = effective_mode.effective_chat_mode(state, slot)
        assert (mode.mode, mode.yolo_scope) == ("yolo", "chat")
        reads = _slot(OTHER, _trust_reads=True)
        assert effective_mode.effective_chat_mode(state, reads).mode == "trust_reads"
        assert effective_mode.effective_chat_mode(state, _slot(OTHER)).mode == "normal"

    def test_the_gateway_grant_is_gateway_yolo(self, home: Path) -> None:
        _boot()
        assert so.safety_override().activate("dashboard").active
        mode = effective_mode.effective_chat_mode(self._state(), _slot(SESSION))
        assert (mode.mode, mode.yolo_scope) == ("yolo", "gateway")


class TestAnOffBeforeTheRestoreHolds:
    """GPT F2 on 79f5828b: Off in the boot window, with nothing live yet, still wins."""

    @pytest.mark.asyncio
    async def test_settings_off_drops_a_kept_gateway_grant_not_restored_yet(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import chat_handlers, mode_scope

        kept_yolo.restore_at_boot()
        assert so.safety_override().activate("dashboard").active
        _new_process()  # the next start serves before the restore runs
        monkeypatch.setattr(chat_handlers, "finish_approval_change", AsyncMock())
        state = SimpleNamespace(notify=lambda *_a: None, push_slots_update=lambda: None)
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_OFF) == ""
        assert kept_grants.read_record(kept_grants.YOLO_RECORD, "yolo") is None
        assert kept_yolo.restore_at_boot() is None
        assert not so.safety_override().is_active()

    def test_per_chat_off_drops_the_unread_record(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _new_process()  # the next start serves before the restore runs
        assert chat_yolo.set_available(False)
        _new_process()  # and it crashes before the restore
        assert _boot() == 0
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF


class TestAnOffStopsTheOldYoloMove:
    """GPT F1 on eb2663d1: an Off covers an old picker YOLO's move to Trust."""

    def test_an_off_after_the_record_was_read_marks_no_move(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = ManualClock(start=1_000_000.0, monotonic_start=500.0)
        clock.install(monkeypatch, kept_yolo)
        kept_yolo.restore_at_boot()
        now = clock.time()
        body = {
            "source": "dashboard",
            "permanent": False,
            "expires_at": now + 600,
            "activated_at": now,
        }
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", body)
        _new_process()
        real_read = kept_grants.read_record

        def _read_then_off(name, kind):
            got = real_read(name, kind)
            if name == kept_grants.YOLO_RECORD:
                so.safety_override().deactivate("dashboard")  # the owner's Off, meanwhile
            return got

        monkeypatch.setattr(kept_grants, "read_record", _read_then_off)
        assert kept_yolo.restore_at_boot() is None
        monkeypatch.setattr(kept_grants, "read_record", real_read)
        assert not yolo_migration.pending()

    @pytest.mark.asyncio
    async def test_settings_off_cancels_a_pending_move(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import chat_handlers, mode_scope

        yolo_migration.mark("dashboard")
        assert yolo_migration.pending()
        monkeypatch.setattr(chat_handlers, "finish_approval_change", AsyncMock())
        state = SimpleNamespace(_slots={}, notify=lambda *_a: None, push_slots_update=lambda: None)
        assert await mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_OFF) == ""
        assert not yolo_migration.pending()
        state._chat_trust_restored = True
        assert await yolo_migration.apply_pending(state) is False

    @pytest.mark.asyncio
    async def test_yolo_scope_moves_run_one_at_a_time(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio

        from kiro_crew.dashboard import mode_scope

        order: list[str] = []
        release = asyncio.Event()

        async def _move(_state, scope, *, source):
            order.append(f"{scope}:start")
            if scope == chat_yolo.SCOPE_GATEWAY:
                await await_until(release, what="the test's release")
            order.append(f"{scope}:end")
            return ""

        monkeypatch.setattr(mode_scope, "_set_yolo_scope", _move)
        state = SimpleNamespace()
        older = asyncio.ensure_future(mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_GATEWAY))
        while "gateway:start" not in order:
            await asyncio.sleep(0)
        newer = asyncio.ensure_future(mode_scope.set_yolo_scope(state, chat_yolo.SCOPE_OFF))
        for _ in range(20):
            await asyncio.sleep(0)
        assert "off:start" not in order
        release.set()
        await asyncio.gather(older, newer)
        assert order == ["gateway:start", "gateway:end", "off:start", "off:end"]


class TestTheGatewayGrantRecordOrder:
    """Pins a base gap deferred to https://github.com/kirodotdev/KiroCrew/issues/55021.

    The record is saved before the grant goes live (``test_gateway_yolo_record.py``);
    an ad-hoc arm is still not fenced by an Off that lands during its audit.
    """

    def test_an_ad_hoc_activation_is_not_fenced_by_an_off_while_it_audits(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Pins a base gap: an off during the audit does not refuse the activation."""
        kept_yolo.restore_at_boot()
        grant = so.safety_override()
        real_log = grant._log_sel
        fired: list[bool] = []

        def _log_then_off(*args, **kwargs):
            if not fired:
                fired.append(True)
                grant.deactivate("dashboard")  # a newer Off from another surface
            return real_log(*args, **kwargs)

        monkeypatch.setattr(grant, "_log_sel", _log_then_off)
        assert grant.activate("dashboard").active
        assert fired


class TestTheOldYoloMoves:
    def test_an_old_picker_record_moves_to_trust_on_all_chats(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = ManualClock(start=1_000_000.0, monotonic_start=500.0)
        clock.install(monkeypatch, kept_yolo)
        kept_yolo.restore_at_boot()
        now = clock.time()
        # The record an earlier release wrote: no ``scope``.
        body = {
            "source": "dashboard",
            "permanent": False,
            "expires_at": now + 600,
            "activated_at": now,
        }
        kept_grants.write_record(kept_grants.YOLO_RECORD, "yolo", body)

        _new_process()
        assert kept_yolo.restore_at_boot() is None
        assert not so.safety_override().is_active()
        # The move is recorded; its banner shows only with the move's outcome.
        assert yolo_migration.pending() and not yolo_migration.notice_pending()

    def test_a_record_of_this_release_comes_back_as_gateway_yolo(self, home: Path) -> None:
        kept_yolo.restore_at_boot()
        assert so.safety_override().activate("dashboard").active
        _new_process()
        assert kept_yolo.restore_at_boot() is not None
        assert so.safety_override().is_active()
        assert not yolo_migration.pending()

    def test_dismissing_the_notice_keeps_it_closed(self, home: Path) -> None:
        yolo_migration.mark("dashboard")
        yolo_migration.dismiss()
        yolo_migration._reset_for_tests()
        assert not yolo_migration.notice_pending()


class TestAnEndReachesTheStoredPolicy:
    """The ``"auto"`` a chat's sub-agents inherit follows its own YOLO's end (r7)."""

    def test_a_tightened_cap_ends_a_running_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        now = [1_000_000.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
        assert chat_yolo.arm(SESSION, "chat-1-a")
        now[0] += 120
        monkeypatch.setattr(so, "yolo_ttl_cap", lambda: 60)
        assert not chat_yolo.live(SESSION)

    def test_the_sweep_ends_a_lapsed_grant_nobody_read(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        now = [1_000_000.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
        assert chat_yolo.arm(SESSION, "chat-1-a")
        calls: list[int] = []
        chat_yolo.set_change_callback(lambda: calls.append(1))
        now[0] += 3601
        chat_yolo.sweep()
        assert calls and SESSION not in chat_yolo._store.grants

    def test_the_sweep_reports_a_policy_mask_and_its_lift(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        calls: list[int] = []
        chat_yolo.set_change_callback(lambda: calls.append(1))
        # A ceiling install holds this mask while it resolves: nothing ends.
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: False)
        chat_yolo.sweep()
        chat_yolo.sweep()
        assert len(calls) == 1  # once per move, not once per tick
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: True)
        chat_yolo.sweep()
        assert len(calls) == 2 and chat_yolo.live(SESSION)

    def test_a_resolved_policy_deny_ends_every_grant_and_a_lift_brings_none_back(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import safety_override_grant as sog

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo.arm(OTHER, "chat-2-b")
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: False)
        # Held here (re-entrant), so no worker thread can do the end meanwhile: it is
        # out of memory before the deny returns, and a permit right after finds none.
        with chat_yolo._store.lock:
            sog._push_yolo_policy()
            assert chat_yolo._store.grants == {}
            # Nor is it on disk: a crash before the rewrite restores nothing.
            assert kept_grants.read_record(kept_grants.CHAT_YOLO_RECORD, "chat_yolo") is None

        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert not chat_yolo.live(SESSION) and not chat_yolo.live(OTHER)
        # The deferred rewrite writes what memory holds, so no grant, whenever it runs.
        chat_yolo._flush()
        body = kept_grants.read_record(kept_grants.CHAT_YOLO_RECORD, "chat_yolo")
        assert body is not None and body["chats"] == []

    def test_a_ceiling_that_still_permits_ends_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import safety_override_grant as sog

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._on_ceiling_invalidating()
        assert not chat_yolo.live(SESSION)  # masked while the install resolves
        sog._push_yolo_policy()
        assert chat_yolo.live(SESSION)

    def test_a_foreign_steer_drops_the_stored_auto_at_once(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_handlers, deny_override

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
        synced: list[object] = []
        monkeypatch.setattr(chat_handlers, "sync_session_policies", synced.append)
        state = SimpleNamespace()
        slot = _slot(SESSION, running=True)
        # A peer's text is the owner's crew at work, so the turn keeps its mode.
        deny_override.note_steer(slot, loop_wake=False, state=state)
        assert getattr(slot, "_turn_foreign_steered", False) is False
        assert synced == []
        deny_override.note_steer(slot, loop_wake=False, state=state, outside_text=True)
        assert slot._turn_foreign_steered is True
        assert synced == [state]
        # An app's steer into a chat with no YOLO of its own re-derives nothing.
        other = _slot(OTHER, running=True)
        deny_override.note_steer(other, loop_wake=False, state=state, outside_text=True)
        assert synced == [state]

    def test_a_mode_picked_for_every_chat_ends_every_chats_own(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo.arm(OTHER, "chat-2-b")
        assert chat_yolo.end_all(reason="picked") == 2
        assert not chat_yolo.live(SESSION) and not chat_yolo.live(OTHER)
        assert chat_yolo.scope() == chat_yolo.SCOPE_CHAT  # YOLO per chat stays on
        assert chat_yolo.end_all(reason="picked") == 0

    def test_trust_denied_keeps_auto_for_the_chat_with_its_own_yolo(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import approval_mode_policy

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: False)
        assert approval_mode_policy.stored_auto_permitted(SESSION)
        assert not approval_mode_policy.stored_auto_permitted(OTHER)
        assert not approval_mode_policy.stored_auto_permitted()

    @pytest.mark.usefixtures("sessions_of")
    def test_the_resync_drops_auto_once_the_chat_yolo_ends(self, home: Path) -> None:
        from kiro_crew.dashboard.chat_api.slot_approval import sync_session_policies

        _boot()
        chat_yolo.set_available(True)
        slot = _slot(SESSION)
        written: dict[str, str] = {}
        state = SimpleNamespace(
            _slots={slot.key: slot},
            sessions=SimpleNamespace(set_approval_policy=written.__setitem__),
        )
        state.is_yolo_active = lambda: dashboard_services.is_yolo_active(state)
        state.yolo_reaches = lambda s, channel_origin=False: dashboard_services.yolo_reaches(
            state, s, channel_origin=channel_origin
        )
        assert chat_yolo.arm(SESSION, "chat-1-a")
        sync_session_policies(state)
        assert written[SESSION] == "auto"
        chat_yolo.end(SESSION)
        sync_session_policies(state)
        assert written[SESSION] == ""


class TestASlackChannelYolo:
    def test_each_request_reads_it_live(self, home: Path) -> None:
        from kiro_crew.slack import channel_yolo

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(chat_yolo.slack_channel_key("C1"), "slack:C1")
        assert channel_yolo.live("C1")
        assert not channel_yolo.live("C2") and not channel_yolo.live("")
        chat_yolo.end(chat_yolo.slack_channel_key("C1"))
        assert not channel_yolo.live("C1")

    @pytest.mark.asyncio
    async def test_off_under_a_policy_deny_ends_the_masked_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import channel_yolo

        _boot()
        chat_yolo.set_available(True)
        key = chat_yolo.slack_channel_key("C1")
        assert chat_yolo.arm(key, "slack:C1")
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: False)
        assert channel_yolo.applies()
        await channel_yolo.run("off", "C1", "slack:U1", "/yolo")
        monkeypatch.setattr(so, "yolo_policy_permits", lambda: True)
        assert not chat_yolo.live(key)

    @pytest.mark.asyncio
    async def test_renew_extends_the_channels_own_yolo_from_now(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import channel_yolo

        mono = [50.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: 1_000_000.0, monotonic=lambda: mono[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: mono[0])
        _boot()
        chat_yolo.set_available(True)
        key = chat_yolo.slack_channel_key("C1")
        assert chat_yolo.arm(key, "slack:C1")
        mono[0] += 3000  # 600 s of the hour left
        assert chat_yolo.remaining_secs(key) <= 600
        reply = await channel_yolo.run("renew", "C1", "slack:U1", "!yolo")
        assert "renewed" in reply
        assert chat_yolo.remaining_secs(key) > 3500

    @pytest.mark.asyncio
    async def test_renew_is_still_held_to_the_cap_from_the_first_arm(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.slack import channel_yolo

        mono = [50.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: 1_000_000.0, monotonic=lambda: mono[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: mono[0])
        monkeypatch.setattr(so, "yolo_ttl_cap", lambda: 3600)
        _boot()
        chat_yolo.set_available(True)
        key = chat_yolo.slack_channel_key("C1")
        assert chat_yolo.arm(key, "slack:C1")
        mono[0] += 3000
        await channel_yolo.run("renew", "C1", "slack:U1", "!yolo")
        assert 0 < chat_yolo.remaining_secs(key) <= 600
        # Turning it on again while on is the same renewal, held to the same cap.
        assert chat_yolo.arm(key, "slack:C1")
        assert 0 < chat_yolo.remaining_secs(key) <= 600

    @pytest.mark.asyncio
    async def test_renew_with_nothing_on_turns_nothing_on(self, home: Path) -> None:
        from kiro_crew.slack import channel_yolo

        _boot()
        chat_yolo.set_available(True)
        reply = await channel_yolo.run("renew", "C1", "slack:U1", "!yolo")
        assert "nothing to renew" in reply
        assert not chat_yolo.live(chat_yolo.slack_channel_key("C1"))


@pytest.mark.usefixtures("sessions_of")
class TestTurningItOnAnswersItsSubAgentCards:
    def test_only_the_cards_of_its_own_chat(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import child_deny_override, interaction_coordinator

        mine, theirs = _slot(SESSION), _slot(OTHER)
        futures = {"a1": MagicMock(done=lambda: False), "a2": MagicMock(done=lambda: False)}
        state = SimpleNamespace(
            _approval_futures=futures,
            _pending_approvals={"a1": {"slot": mine.key}, "a2": {"slot": theirs.key}},
            get_slot={mine.key: mine, theirs.key: theirs}.get,
        )
        monkeypatch.setattr(interaction_coordinator, "is_override_record", lambda r: True)
        monkeypatch.setattr(child_deny_override, "yolo_would_pass", lambda s, r, _stops: True)
        answered: list[str] = []
        monkeypatch.setattr(
            interaction_coordinator.ApprovalCoordinator,
            "resolve_state_override",
            staticmethod(lambda s, aid, action, by="person": answered.append(aid) or True),
        )
        audited: list[str] = []
        child_deny_override.sweep_yolo_override_cards(state, audited.append, session=SESSION)
        assert answered == ["a1"] and audited == ["a1"]


class TestAnEndHoldsOnDisk:
    """r9: the audit fails closed, a failed rewrite drops the record, a boot read
    never undoes an end it raced."""

    def test_the_arm_audit_is_critical(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _boot()
        chat_yolo.set_available(True)
        calls: list[dict] = []
        audit = MagicMock()
        audit.log_api_access.side_effect = lambda **kw: calls.append(kw)
        monkeypatch.setattr(so, "sel", lambda: audit)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert [c.get("critical") for c in calls if c["outcome"] == "enabled"] == [True]

    def test_the_arm_audit_names_its_caller(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        calls: list[dict] = []
        audit = MagicMock()
        audit.log_api_access.side_effect = lambda **kw: calls.append(kw)
        monkeypatch.setattr(so, "sel", lambda: audit)
        assert chat_yolo.arm(SESSION, "chat-1-a", caller="dashboard:chat_yolo:ssm:abc")
        assert [c["caller"] for c in calls if c["outcome"] == "enabled"] == [
            "dashboard:chat_yolo:ssm:abc"
        ]

    def test_a_restore_whose_audit_fails_restores_nothing(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _new_process()

        def _refuse(**kw):
            if kw.get("critical"):
                raise OSError("audit sink down")

        audit = MagicMock()
        audit.log_api_access.side_effect = _refuse
        monkeypatch.setattr(so, "sel", lambda: audit)
        assert _boot() == 0
        assert not chat_yolo.live(SESSION)

    def test_a_failed_rewrite_drops_the_kept_record(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo.arm(OTHER, "chat-2-b")
        with monkeypatch.context() as m:
            m.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)
            assert chat_yolo.end(SESSION)
        _new_process()
        assert _boot() == 0
        assert not chat_yolo.live(SESSION)

    def test_an_off_during_the_boot_read_is_not_undone(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _new_process()
        real_read = kept_grants.read_record

        def _read_then_off(*a, **k):
            body = real_read(*a, **k)
            chat_yolo.set_available(False, reason="scope_off")
            return body

        monkeypatch.setattr(kept_grants, "read_record", _read_then_off)
        assert _boot() == 0
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF
        assert not chat_yolo.live(SESSION)


class TestAllChatsYieldsToANewerPick:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("stage", ["started", "finished"])
    async def test_a_pick_made_while_all_chats_runs_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, stage: str
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        a, b = _slot(SESSION), _slot(OTHER)
        state = SimpleNamespace(_slots={a.key: a, b.key: b}, push_slots_update=lambda: None)
        written: list[str] = []

        async def _apply(state, *, mode, slot, still_live=None, **_kw):
            if slot is a:
                # The owner picks Normal in B meanwhile: still writing, or done.
                mode_scope.begin_pick(state, b)
                b._mode_own_pick = stage == "finished"
            if still_live is not None and not still_live():
                return web.json_response({"ok": False}, status=409)
            written.append(slot.key)
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        assert await mode_scope.apply_all_chats(state, "trust", pressed=a) == 1
        assert written == [a.key]

    @pytest.mark.asyncio
    async def test_approve_for_me_on_all_chats_keeps_a_chat_already_on_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import (
            approve_for_me,
            chat_handlers,
            chat_trust_restart,
            deny_override,
            mode_scope,
        )

        a = _slot(SESSION, running=True)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        keys = {SESSION}
        written: list[str] = []

        async def _apply(state, *, mode, slot, **_kw):
            written.append(mode)
            keys.discard(SESSION)  # the Normal write ends Approve for me
            return chat_handlers.web.json_response({"ok": True})

        monkeypatch.setattr(approve_for_me, "approve_for_me_keys", lambda _s: keys)
        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_trust_restart, "_profile_modes", lambda _s: {})
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        assert await mode_scope.apply_all_chats(state, "approve_for_me", pressed=a) == 1
        assert written == [] and keys == {SESSION}
        # A Trust a card turned on as well outranks it: the press writes, as for any chat.
        a._trust = True
        monkeypatch.setattr(mode_scope, "approve_for_me_on", AsyncMock(return_value=False))
        await mode_scope.apply_all_chats(state, "approve_for_me", pressed=a)
        assert written == ["normal"]

    @pytest.mark.asyncio
    async def test_a_restored_crewmate_chat_its_profile_has_not_seeded_is_skipped(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        a, b = _slot(SESSION), _slot(OTHER)
        state = SimpleNamespace(_slots={a.key: a, b.key: b}, push_slots_update=lambda: None)
        written: list[str] = []

        async def _apply(state, *, mode, slot, **_kw):
            written.append(slot.key)
            return web.json_response({"ok": True})

        asked: list[list[str]] = []

        def _profiles(slots):
            asked.append([s.key for s in slots])
            # B is a crewmate's conductor chat whose Profile says Normal.
            return {b.key: "normal"}

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_trust_restart, "_profile_modes", _profiles)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        assert await mode_scope.apply_all_chats(state, "trust", pressed=a) == 1
        assert written == [a.key]
        assert asked == [[a.key, b.key]]

    @pytest.mark.asyncio
    async def test_a_newer_pick_in_the_pressed_chat_keeps_its_own_pick(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        a, b = _slot(SESSION, _mode_own_pick=True), _slot(OTHER)
        state = SimpleNamespace(_slots={a.key: a, b.key: b}, push_slots_update=lambda: None)

        async def _apply(state, *, mode, slot, still_live=None, **_kw):
            if slot is b:
                # The owner picks Normal in the pressed chat A meanwhile.
                mode_scope.begin_pick(state, a)
                a._mode_own_pick = True
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        await mode_scope.apply_all_chats(state, "trust", pressed=a)
        assert a._mode_own_pick is True

    @pytest.mark.asyncio
    async def test_approve_for_me_waits_for_its_fence_before_the_write(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.agent_sdk import kas_approve_for_me
        from kiro_crew.dashboard import approve_for_me, chat_handlers, mode_scope

        slot = _slot(SESSION)
        state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _k: None))
        monkeypatch.setattr(approve_for_me, "offered_on", lambda _s: True)
        monkeypatch.setattr(approve_for_me, "approve_for_me_permitted", lambda: True)
        monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: False)
        monkeypatch.setattr(kas_approve_for_me, "engine_supported", lambda: True)
        backend = next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))
        monkeypatch.setattr(
            chat_handlers, "_configured_backend_for_slot", AsyncMock(return_value=backend)
        )
        monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)
        monkeypatch.setattr(
            chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=True)
        )
        assert not await mode_scope.approve_for_me_on(state, slot, lambda: False)
        assert approve_for_me.approve_for_me_keys(state) == set()
        # The same call with its fence holding writes the key: the fence was the stop.
        assert await mode_scope.approve_for_me_on(state, slot, lambda: True)
        assert approve_for_me.approve_for_me_keys(state) == {SESSION}

    @pytest.mark.asyncio
    async def test_an_owner_pick_still_writing_when_the_press_writes_never_lands_over_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        a, b = _slot(SESSION), _slot(OTHER)
        state = SimpleNamespace(_slots={a.key: a, b.key: b}, push_slots_update=lambda: None)
        written: list[str] = []

        async def _apply(state, *, mode, slot, still_live=None, **_kw):
            if still_live is not None and not still_live():
                return web.json_response({"ok": False}, status=409)
            written.append(slot.key)
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        # B already has its own pick; a newer row pick in it has not written yet.
        b._mode_own_pick = True
        pick = mode_scope.begin_pick(state, b, own=True)
        assert await mode_scope.apply_all_chats(state, "normal", pressed=a) == 2
        assert written == [a.key, b.key]
        # The press claimed B as it wrote: the older pick is refused, never lands.
        assert not pick.is_newest()
        pick()
        assert b._mode_own_pick is False

    @pytest.mark.asyncio
    async def test_a_press_never_makes_a_later_press_skip_its_own_chat(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        written: list[str] = []

        async def _apply(state, *, mode, slot, still_live=None, **_kw):
            if still_live is not None and not still_live():
                return web.json_response({"ok": False}, status=409)
            written.append(mode)
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        # A Normal press read A's count, then waited while a Trust press ran.
        seen = mode_scope._pick_gens(state).get(mode_scope._session_of(a), 0)
        assert await mode_scope.apply_all_chats(state, "trust", pressed=a) == 1
        assert await mode_scope.apply_all_chats(state, "normal", pressed=a, pressed_seen=seen) == 1
        assert written == ["trust", "normal"]

    @pytest.mark.asyncio
    async def test_a_pick_begun_while_the_press_writes_stays_the_newest(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        newer: list[mode_scope.Pick] = []

        async def _apply(state, *, mode, slot, still_live=None, **_kw):
            # The owner picks Reads in A while the press's write waits.
            newer.append(mode_scope.begin_pick(state, a, own=True))
            assert still_live is not None and not still_live()
            return web.json_response({"ok": False}, status=409)

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        assert await mode_scope.apply_all_chats(state, "normal", pressed=a) == 0
        # The press yielded and took nothing back: the owner's newer pick still lands.
        assert newer and newer[0].is_newest()

    @pytest.mark.asyncio
    async def test_an_older_pick_finishing_after_a_press_leaves_the_chat_following(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a})
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        older = mode_scope.begin_pick(state, a, own=True)
        # An All chats press claimed and wrote A while the older pick ended its YOLO.
        claims = mode_scope._press_claims(state)
        key = mode_scope._session_of(a)
        claims[key] = claims.get(key, 0) + 1
        mode_scope.note_own_pick(state, a, False)
        await mode_scope.after_pick(state, a, owner_set=True, pick=older)
        assert a._mode_own_pick is False

    @pytest.mark.asyncio
    async def test_a_refused_press_claims_no_chat(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, deny_override, mode_scope

        a, b = _slot(SESSION), _slot(OTHER)
        state = SimpleNamespace(_slots={a.key: a, b.key: b}, push_slots_update=lambda: None)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "_profile_modes", lambda _slots: {})

        async def _refused(*_a, **_k):
            return False

        monkeypatch.setattr(mode_scope, "save_widening", _refused)
        # B's Normal row pick is still writing when a Trust press the disk refuses runs.
        pick = mode_scope.begin_pick(state, b, own=True)
        resp = await mode_scope._press_all_chats(state, "trust", a, None)
        assert resp.status == 503
        assert pick.is_newest()

    @pytest.mark.asyncio
    async def test_the_old_yolo_move_leaves_a_chats_own_pick(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, deny_override, mode_scope

        # No press asked for the boot move, so B's own Normal stays.
        a, b = _slot(SESSION), _slot(OTHER, _mode_own_pick=True)
        state = SimpleNamespace(_slots={a.key: a, b.key: b})
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "_profile_modes", lambda _slots: {})
        plan = await mode_scope.all_chats_plan(state, own_picks=False)
        assert [slot for slot, _ in plan] == [a]
        assert [slot for slot, _ in await mode_scope.all_chats_plan(state)] == [a, b]

    @pytest.mark.asyncio
    async def test_a_press_reaches_a_chat_with_its_own_pick(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        # B's Normal was picked in B: All chats still puts it on Trust, and B follows it.
        a, b = _slot(SESSION), _slot(OTHER, _mode_own_pick=True)
        state = SimpleNamespace(_slots={a.key: a, b.key: b}, push_slots_update=lambda: None)
        written: list[tuple[str, str]] = []

        async def _apply(state, *, mode, slot, **_kw):
            written.append((slot.key, mode))
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        assert await mode_scope.apply_all_chats(state, "trust", pressed=a) == 2
        assert written == [(a.key, "trust"), (b.key, "trust")]
        assert b._mode_own_pick is False

    @pytest.mark.asyncio
    async def test_a_newer_all_chats_press_waits_for_the_older_one(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio

        from kiro_crew.dashboard import chat_handlers, mode_scope

        state = SimpleNamespace(_slots={})
        order: list[str] = []
        release = asyncio.Event()

        async def _apply_all(state, mode, pressed=None, pressed_seen=None, **_kw):
            order.append(f"{mode}:start")
            if mode == "trust":
                await await_until(release, what="the test's release")
            order.append(f"{mode}:end")
            return 0

        async def _body(request):
            return request.body, None

        async def _noop(_mode):
            return True

        monkeypatch.setattr(mode_scope, "_owner_only", lambda *_a, **_k: None)
        monkeypatch.setattr(chat_handlers, "read_bounded_json", _body)
        monkeypatch.setattr(mode_scope, "_write_default", _noop)
        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply_all)
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_OFF)

        def _req(mode: str) -> SimpleNamespace:
            return SimpleNamespace(app={"state": state}, body={"mode": mode})

        older = asyncio.ensure_future(mode_scope.api_all_chats_mode(_req("trust")))
        while "trust:start" not in order:
            await asyncio.sleep(0)
        newer = asyncio.ensure_future(mode_scope.api_all_chats_mode(_req("normal")))
        for _ in range(20):
            await asyncio.sleep(0)
        assert "normal:start" not in order  # the newer press waits its turn
        release.set()
        await await_until(asyncio.gather(older, newer), what="both presses")
        assert order == ["trust:start", "trust:end", "normal:start", "normal:end"]

    @pytest.mark.asyncio
    async def test_a_pick_in_the_pressed_chat_while_the_press_waits_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiohttp import web

        from kiro_crew.dashboard import chat_handlers, chat_trust_restart, deny_override, mode_scope

        b = _slot(OTHER)
        state = SimpleNamespace(_slots={b.key: b}, push_slots_update=lambda: None)
        seen = mode_scope._pick_gens(state).get(f"dashboard:{b.key}", 0)  # the press arrives
        mode_scope.begin_pick(state, b, own=True)  # Normal picked in B while it waits
        written: list[str] = []

        async def _apply(state, *, mode, slot, still_live=None, **_kw):
            if still_live is not None and not still_live():
                return web.json_response({"ok": False}, status=409)
            written.append(slot.key)
            return web.json_response({"ok": True})

        monkeypatch.setattr(chat_handlers, "apply_approval_mode", _apply)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(chat_yolo, "end", lambda *_a, **_k: False)
        assert await mode_scope.apply_all_chats(state, "trust", pressed=b, pressed_seen=seen) == 0
        assert written == [] and b._mode_own_pick is True


class TestTheMoveRunsOnce:
    def test_a_failed_done_write_does_not_run_the_move_again(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        yolo_migration.mark("dashboard")
        assert yolo_migration.pending()
        with monkeypatch.context() as m:
            m.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)
            yolo_migration._write(False, True)  # the move ran; its done write fails
        _new_process()
        assert not yolo_migration.pending()


class TestNothingGoesLiveWithoutADurableRecord:
    """GPT F1 on 6415a807: no record, no grant."""

    def test_no_signing_key_refuses_the_arm_and_per_chat(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        assert chat_yolo.set_available(True)
        monkeypatch.setattr(kept_grants, "_mac_key", lambda: None)
        assert chat_yolo.arm(SESSION, "chat-1-a") is False
        assert not chat_yolo.live(SESSION)
        chat_yolo.set_available(False)
        assert chat_yolo.set_available(True) is False
        assert chat_yolo.scope() == chat_yolo.SCOPE_OFF

    def test_a_directory_sync_the_disk_refused_turns_nothing_on(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        assert chat_yolo.set_available(True)

        def _refused(_directory, **_kwargs):
            raise OSError("sync refused")

        with monkeypatch.context() as m:
            m.setattr(kept_grants, "_sync_dir", _refused)
            assert chat_yolo.arm(SESSION, "chat-1-a") is False
            assert not chat_yolo.live(SESSION)
        # The refused grant is not in the record a restart reads.
        _new_process()
        assert _boot() == 0
        assert not chat_yolo.live(SESSION)


class TestAnArmYieldsToANewerEnd:
    def test_an_end_while_the_arm_audits_wins(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        real = chat_yolo._audit

        def _audit_then_end(operation, outcome, resources, *, critical=False, **_kw):
            real(operation, outcome, resources, critical=critical)
            if outcome == "enabled":
                chat_yolo.end(SESSION)  # Normal picked while the arm audits

        monkeypatch.setattr(chat_yolo, "_audit", _audit_then_end)
        assert chat_yolo.arm(SESSION, "chat-1-a") is False
        assert not chat_yolo.live(SESSION)

    def test_an_end_in_another_chat_does_not_refuse_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        real = chat_yolo._audit

        def _audit_then_end_other(operation, outcome, resources, *, critical=False, **_kw):
            real(operation, outcome, resources, critical=critical)
            if outcome == "enabled":
                chat_yolo.end(OTHER)

        monkeypatch.setattr(chat_yolo, "_audit", _audit_then_end_other)
        assert chat_yolo.arm(SESSION, "chat-1-a") is True


class TestAPickNeverEndsANewerOne:
    @pytest.mark.asyncio
    async def test_an_older_pick_leaves_the_yolo_a_newer_pick_armed(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        _boot()
        chat_yolo.set_available(True)
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        older = mode_scope.begin_pick(state, a)  # Normal, still writing
        yolo = mode_scope.begin_pick(state, a)  # then YOLO, which arms first
        assert chat_yolo.arm(SESSION, a.key, pick=yolo.gen or 0, current=yolo.is_newest)
        await mode_scope.after_pick(state, a, owner_set=False, pick=older)
        assert chat_yolo.live(SESSION)
        # The newest pick in the chat still ends it.
        newest = mode_scope.begin_pick(state, a)
        await mode_scope.after_pick(state, a, owner_set=False, pick=newest)
        assert not chat_yolo.live(SESSION)

    @pytest.mark.asyncio
    async def test_a_newer_pick_that_armed_nothing_does_not_keep_the_yolo(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_trust_restart, mode_scope

        _boot()
        chat_yolo.set_available(True)
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        monkeypatch.setattr(chat_trust_restart, "note_trust_changed", lambda: None)
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        armed = mode_scope.begin_pick(state, a)
        assert chat_yolo.arm(SESSION, a.key, pick=armed.gen or 0, current=armed.is_newest)
        normal = mode_scope.begin_pick(state, a)
        refused = mode_scope.begin_pick(state, a)  # a later pick the route refused
        refused()
        await mode_scope.after_pick(state, a, owner_set=False, pick=normal)
        assert not chat_yolo.live(SESSION)

    def test_an_older_yolo_request_never_arms_over_a_newer_pick(self, home: Path) -> None:
        from kiro_crew.dashboard import mode_scope

        _boot()
        chat_yolo.set_available(True)
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a})
        yolo = mode_scope.begin_pick(state, a)
        mode_scope.begin_pick(state, a)  # Normal, picked and ended while YOLO audited
        assert not chat_yolo.arm(SESSION, a.key, pick=yolo.gen or 0, current=yolo.is_newest)
        assert not chat_yolo.live(SESSION)

    @pytest.mark.asyncio
    async def test_a_yolo_request_a_newer_pick_overtook_leaves_its_approve_for_me(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_handlers, deny_override, mode_scope

        _boot()
        chat_yolo.set_available(True)
        a = _slot(SESSION)
        state = SimpleNamespace(_slots={a.key: a}, push_slots_update=lambda: None)
        monkeypatch.setattr(deny_override, "slot_is_owners", lambda _s: True)
        ended: list[object] = []
        monkeypatch.setattr(
            chat_handlers, "end_approve_for_me", AsyncMock(side_effect=lambda *a: ended.append(a))
        )
        yolo = mode_scope.begin_pick(state, a)
        real_arm = chat_yolo.arm

        def _arm_then_overtaken(*args, **kwargs):
            armed = real_arm(*args, **kwargs)
            mode_scope.begin_pick(state, a)  # Approve for me, picked while this armed
            return armed

        monkeypatch.setattr(chat_yolo, "arm", _arm_then_overtaken)
        answer = await mode_scope.chat_yolo_pick(
            state, a, owner_set=True, audit_caller=lambda label: label, pick=yolo
        )
        assert answer.status == 409
        assert ended == [] and a._mode_own_pick is False
        assert not chat_yolo.live(SESSION)


class TestATurnOffBeforeTheRestore:
    def test_settings_off_before_the_boot_restore_keeps_the_kept_grants_out(
        self, home: Path
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _new_process()
        # The dashboard serves before the restore runs: the owner turns YOLO off.
        chat_yolo.set_available(False)
        assert _boot() == 0
        assert not chat_yolo.live(SESSION)

    def test_a_chat_pick_before_the_boot_restore_keeps_only_that_chat_out(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo.arm(OTHER, "chat-2-b")
        _new_process()
        chat_yolo.end(SESSION)  # Normal picked in chat 1 before the restore
        assert _boot() == 1
        assert not chat_yolo.live(SESSION) and chat_yolo.live(OTHER)

    def test_a_yolo_asked_for_before_the_boot_restore_is_refused(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(so, "resolve_configured_duration", lambda: (6 * 3600, False))
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")  # six hours, kept for the next start
        assert chat_yolo.arm(OTHER, "chat-2-b")
        _new_process()
        # The dashboard serves before the restore runs: nothing can be saved yet,
        # so turning YOLO on is refused and nothing goes live.
        assert chat_yolo.set_available(True) is False
        assert chat_yolo.arm(SESSION, "chat-1-a") is False
        assert not chat_yolo.live(SESSION)
        assert _boot() == 2  # both kept grants come back
        assert chat_yolo.remaining_secs(SESSION) > 1800


class TestASubAgentsWaitingCard:
    def test_the_chats_yolo_answers_its_sub_agents_ordinary_card(self, home: Path) -> None:
        import asyncio

        from kiro_crew.dashboard import mode_scope

        _boot()
        chat_yolo.set_available(True)
        # The sweep runs right after the chat's own YOLO is turned on.
        assert chat_yolo.arm(SESSION, "chat-1-a")
        loop = asyncio.new_event_loop()
        try:
            a, b = _slot(SESSION), _slot(OTHER)
            mine, theirs, person = (loop.create_future() for _ in range(3))
            answered: dict[str, bool] = {}

            def _resolve(aid: str, ok: bool) -> None:
                answered[aid] = ok

            state = SimpleNamespace(
                _slots={a.key: a, b.key: b},
                _approval_futures={"mine": mine, "theirs": theirs, "person": person},
                _pending_approvals={
                    "mine": {"source": "subagent", "slot": a.key},
                    "theirs": {"source": "subagent", "slot": b.key},
                    "person": {"source": "subagent", "slot": a.key, "person_only": True},
                },
                resolve_approval=_resolve,
                subagents=_runs((SESSION, True)),
            )
            assert mode_scope.sweep_subagent_approvals(state, SESSION, lambda c: c) == 1
            assert answered == {"mine": True}
        finally:
            loop.close()


class TestTheRecordWrite:
    def test_the_write_runs_with_the_store_lock_free(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        _boot()
        free: list[bool] = []
        real = kept_grants._synced_tmp

        def _write(*args, **kwargs):
            def _probe() -> None:
                got = chat_yolo._store.lock.acquire(blocking=False)
                free.append(got)
                if got:
                    chat_yolo._store.lock.release()

            probe = threading.Thread(target=_probe)
            probe.start()
            probe.join(timeout=10)
            return real(*args, **kwargs)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _write)
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert free and all(free)

    def test_a_refused_record_delete_is_not_reported_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.last_write_saved()
        monkeypatch.setattr(kept_grants, "remove_record", lambda *_a, **_k: False)
        monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
        chat_yolo.set_available(False)  # nothing left to keep: the record should go
        assert not chat_yolo.last_write_saved()

    def test_a_revoke_survives_a_crash_right_after_it_returns(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only what a directory sync made durable is left after the crash."""
        record = kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD
        durable: list[bytes | None] = []
        real_sync = kept_grants._sync_dir

        def _sync(directory, **kwargs):
            real_sync(directory, **kwargs)
            durable.append(record.read_bytes() if record.exists() else None)

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _sync(record.parent)  # the disk caught up with the arm
        assert chat_yolo.end(SESSION)
        # The crash: every change no sync covered is lost.
        last = durable[-1]
        if last is None:
            record.unlink(missing_ok=True)
        else:
            record.write_bytes(last)
        _new_process()
        _boot()
        assert not chat_yolo.live(SESSION)


def _runs(*parents: tuple[str, bool]) -> SimpleNamespace:
    """A sub-agent manager whose live runs hang off *parents*: ``(parent key, follows)``."""
    agents = {
        f"r{i}": SimpleNamespace(
            id=f"r{i}",
            done=False,
            conversation_key="",
            parent_session_key=parent,
            _deny_follows_chat_mode=follows,
        )
        for i, (parent, follows) in enumerate(parents)
    }
    return SimpleNamespace(_agents=agents)


class TestTurningItOnAnswersOnlyTurnsItReaches:
    """A chat's own YOLO, turned on, answers the waiting cards of a turn it reaches
    (``effective_mode.chat_yolo_reaches``) and leaves a cron delivery's or a
    teammate's turn waiting, in the chat and in its sub-agents."""

    @staticmethod
    def _running(owner_turn: bool) -> SimpleNamespace:
        slot = _slot(SESSION, running=True)
        slot._turn_owner_sent = owner_turn
        return slot

    @pytest.mark.parametrize("owner_turn", [True, False])
    def test_a_sub_agents_card(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, owner_turn: bool
    ) -> None:
        from kiro_crew import sel as sel_module
        from kiro_crew.dashboard import mode_scope

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        monkeypatch.setattr(sel_module, "sel", MagicMock())
        slot = self._running(owner_turn)
        answered: list[str] = []
        state = SimpleNamespace(
            _slots={slot.key: slot},
            _approval_futures={"a1": MagicMock(done=lambda: False)},
            _pending_approvals={"a1": {"source": "subagent", "slot": slot.key}},
            resolve_approval=lambda aid, ok: answered.append(aid),
            subagents=_runs((SESSION, True)),
        )
        count = mode_scope.sweep_subagent_approvals(state, SESSION, lambda label: label)
        assert answered == (["a1"] if owner_turn else []) and count == len(answered)

    @pytest.mark.parametrize("follows", [True, False])
    def test_a_sub_agent_a_foreign_turn_started_under_an_idle_chat(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, follows: bool
    ) -> None:
        from kiro_crew import sel as sel_module
        from kiro_crew.dashboard import mode_scope

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        monkeypatch.setattr(sel_module, "sel", MagicMock())
        slot = _slot(SESSION)  # the cron or teammate turn that spawned it has ended
        answered: list[str] = []
        state = SimpleNamespace(
            _slots={slot.key: slot},
            _approval_futures={"a1": MagicMock(done=lambda: False)},
            _pending_approvals={"a1": {"source": "subagent", "slot": slot.key}},
            resolve_approval=lambda aid, ok: answered.append(aid),
            # A nested run: the one it hangs off was spawned from the chat.
            subagents=_runs((SESSION, True), ("subagent:r0", follows)),
        )
        mode_scope.sweep_subagent_approvals(state, SESSION, lambda label: label)
        assert answered == (["a1"] if follows else [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner_turn", [True, False])
    async def test_the_chats_own_card(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, owner_turn: bool
    ) -> None:
        from kiro_crew.dashboard import (
            chat_handlers,
            child_deny_override,
            kas_workflow_triggers,
            mode_scope,
        )

        _boot()
        chat_yolo.set_available(True)
        slot = self._running(owner_turn)
        state = SimpleNamespace(
            _slots={slot.key: slot},
            _approval_futures={},
            _pending_approvals={},
            push_slots_update=lambda: None,
        )
        swept: list[str] = []
        monkeypatch.setattr(
            chat_handlers, "_sweep_pending_approvals", lambda _st, s, *_a: swept.append(s.key)
        )
        monkeypatch.setattr(chat_handlers, "end_approve_for_me", AsyncMock())
        monkeypatch.setattr(chat_handlers, "finish_approval_change", AsyncMock())
        monkeypatch.setattr(child_deny_override, "sweep_yolo_override_cards", lambda *a, **k: None)
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        monkeypatch.setattr(kas_workflow_triggers, "recheck_step_approvals", AsyncMock())
        pick = mode_scope.begin_pick(state, slot)
        answer = await mode_scope.chat_yolo_pick(
            state, slot, owner_set=True, audit_caller=lambda label: label, pick=pick
        )
        assert answer.status == 200 and chat_yolo.live(SESSION)
        assert swept == ([slot.key] if owner_turn else [])


class TestTurningItOnAnswersOverrideCardsOnlyForRunsItReaches:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("follows", [True, False])
    async def test_a_foreign_run_under_the_chat_keeps_every_override_card(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, follows: bool
    ) -> None:
        from kiro_crew.dashboard import (
            chat_handlers,
            child_deny_override,
            kas_workflow_triggers,
            mode_scope,
        )

        _boot()
        chat_yolo.set_available(True)
        slot = _slot(SESSION)
        state = SimpleNamespace(
            _slots={slot.key: slot},
            _approval_futures={},
            _pending_approvals={},
            push_slots_update=lambda: None,
            subagents=_runs((SESSION, follows)),
        )
        swept: list[str] = []
        monkeypatch.setattr(chat_handlers, "_sweep_pending_approvals", lambda *_a: None)
        monkeypatch.setattr(chat_handlers, "end_approve_for_me", AsyncMock())
        monkeypatch.setattr(chat_handlers, "finish_approval_change", AsyncMock())
        monkeypatch.setattr(
            child_deny_override,
            "sweep_yolo_override_cards",
            lambda *_a, session="", **_k: swept.append(session),
        )
        monkeypatch.setattr(mode_scope, "record_or_notify", AsyncMock())
        monkeypatch.setattr(kas_workflow_triggers, "recheck_step_approvals", AsyncMock())
        pick = mode_scope.begin_pick(state, slot)
        answer = await mode_scope.chat_yolo_pick(
            state, slot, owner_set=True, audit_caller=lambda label: label, pick=pick
        )
        assert answer.status == 200
        assert swept == ([SESSION] if follows else [])


class TestAStopEndsAPendingMove:
    @pytest.mark.asyncio
    async def test_a_move_a_user_stop_cut_short_never_runs_after_the_restart(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import approval_mode_policy
        from kiro_crew.dashboard import mode_scope

        applied: list[str] = []

        async def _apply(_state, mode, *_a, **_k):
            applied.append(mode)
            return 1

        monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _m: True)
        monkeypatch.setattr(mode_scope, "_write_default", AsyncMock())
        monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
        kept_grants.boot_verdict()  # this boot follows an ordinary exit
        assert yolo_migration.mark("dashboard") and yolo_migration.pending()
        # The owner stops the gateway before the chats are back, then starts it.
        assert kept_grants.mark_user_stop("cli")
        _new_process()
        state = SimpleNamespace(_chat_trust_restored=True, push_slots_update=lambda: None)
        assert await yolo_migration.apply_pending(state) is False
        assert applied == []
        assert not yolo_migration.pending() and not yolo_migration.notice_pending()
        assert not (kept_grants.kept_dir() / kept_grants.MIGRATION_RECORD).exists()

    def test_a_record_the_disk_kept_after_a_user_stop_runs_no_move(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kept_grants.boot_verdict()
        assert yolo_migration.mark("dashboard")
        assert kept_grants.mark_user_stop("cli")
        _new_process()
        with monkeypatch.context() as m:
            m.setattr(kept_grants, "_remove", lambda _path: None)  # every delete refused
            assert not yolo_migration.pending()
        # The mark stays with the record, so the next boot is still one after the stop.
        assert (kept_grants.kept_dir() / kept_grants.USER_STOP_FILE).exists()
        _new_process()
        assert kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP
        assert not yolo_migration.pending()

    def test_a_restart_with_no_user_stop_still_runs_it(self, home: Path) -> None:
        kept_grants.boot_verdict()
        assert yolo_migration.mark("dashboard")
        _new_process()
        assert yolo_migration.pending()


class TestAnArmIsSavedBeforeItIsOn:
    def test_a_write_the_disk_refused_turns_nothing_on(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        with monkeypatch.context() as m:
            m.setattr(kept_grants, "commit_then_publish", lambda *_a, **_k: False)
            assert chat_yolo.arm(SESSION, "chat-1-a") is False
            assert not chat_yolo.live(SESSION)
        # The disk takes it now: the retry is on, and on disk.
        assert chat_yolo.arm(SESSION, "chat-1-a") is True
        assert chat_yolo.live(SESSION) and chat_yolo.last_write_saved()
        _new_process()
        assert _boot() == 1

    def test_the_grant_is_on_disk_when_it_becomes_live(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        real = kept_grants._sync_dir
        seen: list[bool] = []

        def _sync(*a, **k):
            real(*a, **k)
            seen.append(chat_yolo.live(SESSION))  # memory once the record is durable

        monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert seen == [False] and chat_yolo.live(SESSION)


class TestARunningSubAgentFollowsItsChatsYolo:
    """A sub-agent started before its chat's own YOLO was on: the YOLO, read per
    request, reaches its later calls and lifts the soft-confirm hold, only for a run
    spawned from a turn that follows the chat's mode, in a chat a person drives."""

    @staticmethod
    def _state(slot: SimpleNamespace) -> SimpleNamespace:
        return SimpleNamespace(get_slot={slot.key: slot}.get)

    @pytest.mark.parametrize(
        ("follows", "root", "owner_turn", "reaches"),
        [
            (True, SESSION, None, True),  # an owner's run, the chat idle
            (True, SESSION, True, True),  # the owner's turn is running
            (False, SESSION, None, False),  # a cron's or teammate's run
            (True, SESSION, False, True),  # a teammate's turn runs now: still the owner's run
            (True, "", None, False),  # no root chat
            (True, "cron:nightly", None, False),  # a root that is no dashboard chat
        ],
    )
    def test_the_root_chats_yolo_reaches_the_run(
        self, home: Path, follows: bool, root: str, owner_turn: bool | None, reaches: bool
    ) -> None:
        from kiro_crew.dashboard.child_deny_override import spawned_child_chat_yolo

        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        slot = _slot(SESSION, running=owner_turn is not None)
        slot._turn_owner_sent = owner_turn is True
        slot._others_wrote = False
        info = SimpleNamespace(_deny_follows_chat_mode=follows)
        assert spawned_child_chat_yolo(root, info, state=self._state(slot)) is reaches
        chat_yolo.end(SESSION)
        assert spawned_child_chat_yolo(root, info, state=self._state(slot)) is False

    @pytest.mark.asyncio
    async def test_the_grant_asks_the_chats_yolo_on_each_request(self, home: Path) -> None:
        from kiro_crew.tool_permission import ParentPolicyAuto

        live = [False]
        grant = ParentPolicyAuto("", None, trust_gated=True, chat_yolo=lambda: live[0])
        assert await grant.offer(MagicMock()) is None
        live[0] = True  # the owner turns the chat's YOLO on while the run works
        hit = await grant.offer(MagicMock())
        assert hit is not None and hit.reason == "parent_policy_auto"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("only_yolo", "follows", "granted"),
        [(True, False, False), (True, True, True), (False, False, True)],
    )
    async def test_an_inherited_auto_resting_on_the_chats_yolo_checks_the_runs_origin(
        self,
        home: Path,
        monkeypatch: pytest.MonkeyPatch,
        only_yolo: bool,
        follows: bool,
        granted: bool,
    ) -> None:
        from kiro_crew import approval_mode_policy
        from kiro_crew.tool_permission import ParentPolicyAuto

        monkeypatch.setattr(approval_mode_policy, "stored_auto_permitted", lambda _s="": True)
        grant = ParentPolicyAuto(
            "auto",
            None,
            trust_gated=True,
            session=SESSION,
            chat_yolo=lambda: follows,
            chat_yolo_only=lambda: only_yolo,
        )
        # A run a teammate's or a channel's turn started under a chat whose "auto"
        # is its own YOLO alone keeps its card; Trust's "auto" is unchanged.
        assert (await grant.offer(MagicMock()) is not None) is granted

    @pytest.mark.parametrize(("follows", "starts"), [(True, True), (False, False)])
    def test_a_spawn_starts_unasked_on_the_chats_yolo_only_from_its_own_turn(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, follows: bool, starts: bool
    ) -> None:
        from kiro_crew.dashboard import deny_override
        from kiro_crew.subagent_manager import turn_session

        monkeypatch.setattr(turn_session, "approval_policy_of", lambda _m, _k: "auto")
        monkeypatch.setattr(
            "kiro_crew.dashboard.child_deny_override.auto_rests_on_chat_yolo",
            lambda _root, state=None: True,
        )
        # The run's own flag, whatever the task that starts it was asked for: the pump
        # starts a queued member outside its spawn's context.
        with deny_override.spawn_mode(None, not follows):
            started = turn_session.parent_auto_starts_spawn(MagicMock(), SESSION, "", follows)
        assert started is starts

    def test_what_a_stored_auto_rests_on(self, home: Path) -> None:
        from kiro_crew.dashboard.child_deny_override import auto_rests_on_chat_yolo

        _boot()
        chat_yolo.set_available(True)
        slot = _slot(SESSION)
        state = SimpleNamespace(get_slot={slot.key: slot}.get)
        assert auto_rests_on_chat_yolo(SESSION, state=state) is False  # no YOLO of its own
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert auto_rests_on_chat_yolo(SESSION, state=state) is True
        slot._trust = True  # the chat's own Trust also writes it
        assert auto_rests_on_chat_yolo(SESSION, state=state) is False
        assert auto_rests_on_chat_yolo("cron:nightly", state=state) is False
        # An unreadable root while that YOLO is live: the origin check still applies.
        assert auto_rests_on_chat_yolo(SESSION, state=SimpleNamespace()) is True

    def test_the_chats_yolo_lifts_the_soft_confirm_hold(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import tool_permission

        monkeypatch.setattr(tool_permission, "_attended", lambda *_a: True)
        live = [False]
        policy = SimpleNamespace(soft_confirm=True, chat_yolo=lambda: live[0])
        assert tool_permission._soft_asks(MagicMock(), policy, False) is True
        live[0] = True
        assert tool_permission._soft_asks(MagicMock(), policy, False) is False


class TestAPickForEveryChatEndsEveryChatsYolo:
    """The revoke wins: an every-chat Normal ends each chat's own YOLO, newer ones too."""

    def test_end_all_ends_every_grant_and_fences_an_arm_in_flight(self, home: Path) -> None:
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a", pick=1)
        assert chat_yolo.arm(OTHER, "chat-2-b", pick=5)
        assert chat_yolo.end_all(reason="picked") == 2
        assert not chat_yolo.live(SESSION) and not chat_yolo.live(OTHER)


class TestARefusedArmLeavesNoRecord:
    """GPT r85: an arm refused after its record was renamed in place keeps nothing."""

    def test_an_end_during_the_sync_leaves_no_restorable_grant(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _boot()
        chat_yolo.set_available(True)
        real_sync = kept_grants._sync_dir
        fired: list[bool] = []

        def _end_during_sync(directory, **kwargs):
            real_sync(directory, **kwargs)
            if not fired:
                fired.append(True)
                chat_yolo.end(SESSION)  # a newer Normal pick, meanwhile

        monkeypatch.setattr(kept_grants, "_sync_dir", _end_during_sync)
        assert chat_yolo.arm(SESSION, "chat-1-a") is False
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        assert not chat_yolo.live(SESSION)
        _new_process()
        assert _boot() == 0
        assert not chat_yolo.live(SESSION)


def test_a_refused_flush_drops_the_record_durably(home: Path, monkeypatch) -> None:
    # A record that still holds a grant memory has ended.
    assert kept_grants.write_record(kept_grants.CHAT_YOLO_RECORD, "chat_yolo", {"grants": []})
    synced: list[bool] = []
    real_sync = kept_grants._sync_dir

    def _sync(directory: Path, *, best_effort: bool = True) -> None:
        synced.append(best_effort)
        real_sync(directory, best_effort=best_effort)

    monkeypatch.setattr(kept_grants, "commit_then_publish", lambda *a, **k: False)
    monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
    chat_yolo._store.armed = True
    assert chat_yolo._flush() is False
    assert not (kept_grants.kept_dir() / kept_grants.CHAT_YOLO_RECORD).exists()
    # The unlink alone could come back after a power loss: its directory is synced too.
    assert synced == [False]
