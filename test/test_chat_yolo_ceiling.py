"""A ceiling install never lets a chat's own (per-chat) YOLO "auto" through.

While a new approval-policy ceiling resolves, and after a deny ends the grant,
the stored "auto" a chat's own YOLO wrote is refused for that chat, its
dedicated sub-agents and sub-agents on its shared runtime; a live grant keeps it,
and so does the chat's own Trust. A re-derive inside the mask withdraws nothing.
Split from ``test_chat_yolo`` (file line cap); its fixtures and helpers are reused.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_chat_yolo import OTHER, SESSION, _boot, _slot, home  # noqa: F401  (home: fixture)

from kiro_crew import platform_compat
from kiro_crew import safety_override as so
from kiro_crew.dashboard import chat_yolo


class TestACeilingInstallRefusesTheChatsYoloAuto:
    @staticmethod
    def _stored_auto(home: Path, sessions: list[str]):  # noqa: F811
        """Each session's stored policy "auto", read through the real masking getter."""
        from kiro_crew.session_allocation import SessionAllocationService

        stored = {s: SimpleNamespace(approval_policy="auto") for s in sessions}
        boundary = SimpleNamespace(_sessions=stored, _owner=SimpleNamespace(_fold_key=lambda k: k))
        return stored, lambda key: SessionAllocationService.get_approval_policy(boundary, key)

    def test_a_spawn_inside_the_resolve_never_reads_the_chats_yolo_auto(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """The outgoing ceiling denies trust, the incoming one denies yolo and permits it."""
        from kiro_crew import approval_mode_policy as amp
        from kiro_crew import safety_override_grant as sog

        _boot()
        chat_yolo.set_available(True)
        trust_ok = [False]  # the outgoing ceiling denies trust
        monkeypatch.setattr(amp, "session_mode_permitted", lambda m: m == "trust" and trust_ok[0])
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(SESSION, "chat-1-a")
        stored, read = self._stored_auto(home, [SESSION])
        assert read(SESSION) == "auto"

        seen: list[str] = []

        def _resolve(_mode: str) -> bool:
            trust_ok[0] = True  # the incoming ceiling, published, permits trust
            # A resync racing the install writes the chat's "auto" again: the read
            # decides from the grant, not from what the store holds.
            stored[SESSION].approval_policy = "auto"
            seen.append(read(SESSION))  # what a spawn reads here
            return False  # and denies yolo

        monkeypatch.setattr(so, "approval_mode_permitted", _resolve)
        sog._on_ceiling_invalidating()
        sog._push_yolo_policy()
        assert seen == [""]
        assert not chat_yolo.live(SESSION)
        assert read(SESSION) == "", "the ended grant's stale auto stays refused"

    def test_a_sub_agent_spawn_inside_the_resolve_never_reads_the_roots_yolo_auto(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """A sub-agent's own stored "auto" came from its root chat's YOLO: the root vetoes it."""
        from kiro_crew import safety_override_grant as sog
        from kiro_crew.session_allocation import SessionAllocationService

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(SESSION, "chat-1-a")
        child = "subagent:c1"
        stored = {child: SimpleNamespace(approval_policy="auto")}
        boundary = SimpleNamespace(_sessions=stored, _owner=SimpleNamespace(_fold_key=lambda k: k))

        def read() -> str:
            return SessionAllocationService.get_approval_policy(
                boundary, child, yolo_session=SESSION
            )

        assert read() == "auto"  # trust is permitted throughout
        seen: list[str] = []

        def _resolve(_mode: str) -> bool:
            seen.append(read())  # what a spawn from the sub-agent reads here
            return False  # the incoming ceiling denies yolo

        monkeypatch.setattr(so, "approval_mode_permitted", _resolve)
        sog._on_ceiling_invalidating()
        sog._push_yolo_policy()
        assert seen == [""]
        assert read() == "", "the root's ended grant keeps refusing until re-derived"

    def test_a_shared_runtime_sub_agent_spawn_inside_the_resolve_is_not_auto(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """A sub-agent on its parent's runtime has no stored policy: the root still vetoes."""
        from kiro_crew import safety_override_grant as sog
        from kiro_crew.session_allocation import SessionAllocationService
        from kiro_crew.subagent_manager.turn_session import approval_policy_of

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(SESSION, "chat-1-a")
        boundary = SimpleNamespace(_sessions={}, _owner=SimpleNamespace(_fold_key=lambda k: k))
        run = SimpleNamespace(
            id="c1",
            conversation_key="subagent:c1",
            done=False,
            started=1.0,
            _session_sharing=True,
            _approval_lineage=((SESSION, 0),),
        )
        manager = SimpleNamespace(
            _agents={"c1": run},
            _sessions=SimpleNamespace(
                get_approval_policy=lambda key, **kw: SessionAllocationService.get_approval_policy(
                    boundary, key, **kw
                ),
                approval_revocation=lambda key: 0,
            ),
        )
        assert approval_policy_of(manager, "subagent:c1") == "auto"
        seen: list[str] = []

        def _resolve(_mode: str) -> bool:
            seen.append(approval_policy_of(manager, "subagent:c1"))
            return False  # the incoming ceiling denies yolo

        monkeypatch.setattr(so, "approval_mode_permitted", _resolve)
        sog._on_ceiling_invalidating()
        sog._push_yolo_policy()
        assert seen == [""]
        assert approval_policy_of(manager, "subagent:c1") == ""

    def test_a_dedicated_sub_agents_auto_ends_with_the_roots_re_derive(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """A deny ends the root's YOLO; once the root re-derives, its child's "auto" goes too."""
        from kiro_crew import approval_mode_policy as amp
        from kiro_crew import safety_override_grant as sog
        from kiro_crew.session_allocation import SessionAllocationService
        from kiro_crew.subagent_manager.turn_session import approval_policy_of

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(SESSION, "chat-1-a")
        child = "subagent:c1"
        stored = {child: SimpleNamespace(approval_policy="auto")}
        boundary = SimpleNamespace(_sessions=stored, _owner=SimpleNamespace(_fold_key=lambda k: k))
        revocations: dict[str, int] = {}
        run = SimpleNamespace(
            id="c1",
            conversation_key=child,
            done=False,
            started=1.0,
            _session_sharing=False,
            _approval_lineage=((SESSION, 0),),
        )
        manager = SimpleNamespace(
            _agents={"c1": run},
            _sessions=SimpleNamespace(
                get_approval_policy=lambda key, **kw: SessionAllocationService.get_approval_policy(
                    boundary, key, **kw
                ),
                approval_revocation=lambda key: revocations.get(key, 0),
            ),
        )
        assert approval_policy_of(manager, child) == "auto"
        # The incoming ceiling denies yolo and permits trust.
        monkeypatch.setattr(amp, "session_mode_permitted", lambda m: m != "approve_for_me")
        monkeypatch.setattr(so, "approval_mode_permitted", lambda m: m != "yolo")
        sog._on_ceiling_invalidating()
        sog._push_yolo_policy()
        assert approval_policy_of(manager, child) == ""
        # The root's re-derive: its policy leaves "auto" (a revocation stamp) and its
        # ended marker clears. The child's stored "auto" must stay refused.
        revocations[SESSION] = 1
        chat_yolo.mark_synced(chat_yolo.take_unsynced())
        assert approval_policy_of(manager, child) == ""

    @pytest.mark.asyncio
    # The founder: a chat holding Trust only, or a sub-agent with no run left to read.
    @pytest.mark.parametrize("founder", [SESSION, "subagent:c0"])
    async def test_a_continued_run_is_held_to_the_continuing_chats_yolo_too(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, founder: str  # noqa: F811
    ) -> None:
        """Continued in a chat whose own YOLO gave its "auto": that YOLO's mask refuses it."""
        from unittest.mock import MagicMock

        from kiro_crew import safety_override_grant as sog
        from kiro_crew.session_allocation import SessionAllocationService
        from kiro_crew.subagent_manager.turn_session import (
            approval_policy_of,
            parent_trust_revoked,
            yolo_session_of,
        )
        from kiro_crew.tool_permission import ParentPolicyAuto

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(OTHER, "chat-2-b")
        child = "subagent:c1"
        stored = {child: SimpleNamespace(approval_policy="auto")}
        boundary = SimpleNamespace(_sessions=stored, _owner=SimpleNamespace(_fold_key=lambda k: k))
        lineage = ((founder, 0), (OTHER, 0))  # the founder's, then the continuing chat's
        run = SimpleNamespace(
            id="c1",
            conversation_key=child,
            done=False,
            started=1.0,
            _session_sharing=False,
            _approval_lineage=lineage,
        )
        manager = SimpleNamespace(
            _agents={"c1": run},
            _sessions=SimpleNamespace(
                get_approval_policy=lambda key, **kw: SessionAllocationService.get_approval_policy(
                    boundary, key, **kw
                ),
                approval_revocation=lambda key: 0,
            ),
        )
        # The run's own tool calls, as the run builds their grant.
        grant = ParentPolicyAuto(
            "auto",
            parent_trust_revoked(manager._sessions, lineage),
            session=yolo_session_of(lineage, OTHER),
        )
        assert approval_policy_of(manager, child) == "auto"
        assert await grant.offer(MagicMock()) is not None

        sog._on_ceiling_invalidating()  # masked while the new ceiling resolves
        assert approval_policy_of(manager, child) == "", "a nested spawn is not auto"
        assert await grant.offer(MagicMock()) is None, "nor is the run's own call"
        sog._push_yolo_policy()  # the ceiling permits yolo: the live grant keeps it
        assert approval_policy_of(manager, child) == "auto"
        assert await grant.offer(MagicMock()) is not None

    def test_a_permitting_install_keeps_each_live_chats_auto(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew import safety_override_grant as sog

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(SESSION, "chat-1-a")
        assert chat_yolo.arm(OTHER, "chat-2-b")
        _stored, read = self._stored_auto(home, [SESSION, OTHER])

        sog._on_ceiling_invalidating()
        assert (read(SESSION), read(OTHER)) == ("", "")  # masked while it resolves
        chat_yolo.end(SESSION)  # one chat ends its YOLO meanwhile
        sog._push_yolo_policy()
        assert read(OTHER) == "auto", "a live chat keeps its auto after a permitting install"
        assert read(SESSION) == "", "an ended chat's auto is refused until re-derived"

    def test_a_grant_that_lapses_during_the_install_keeps_no_auto(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        from kiro_crew import safety_override_grant as sog

        now = [1_000_000.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
        monkeypatch.setattr(so, "resolve_configured_duration", lambda: (60, False))
        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _stored, read = self._stored_auto(home, [SESSION])
        assert read(SESSION) == "auto"

        sog._on_ceiling_invalidating()
        now[0] += 61  # the grant lapses while the ceiling resolves
        sog._push_yolo_policy()
        assert read(SESSION) == ""
        assert chat_yolo.ended_unsynced(SESSION)

    def test_a_lapse_first_seen_by_the_read_refuses_even_if_the_resync_runs_inline(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        now = [1_000_000.0]
        monkeypatch.setattr(
            chat_yolo, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
        )
        monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
        monkeypatch.setattr(so, "resolve_configured_duration", lambda: (60, False))
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _stored, read = self._stored_auto(home, [SESSION])
        # A change callback that re-derives at once, as ``sync_session_policies`` would.
        chat_yolo.set_change_callback(lambda: chat_yolo.mark_synced(chat_yolo.take_unsynced()))
        now[0] += 61  # the lapse is first seen by this read
        assert read(SESSION) == ""

    @pytest.mark.asyncio
    async def test_a_chats_own_trust_keeps_its_auto_while_the_install_masks_its_yolo(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """A chat holding Trust, then its own YOLO: the mask hides the YOLO, not the Trust."""
        from unittest.mock import MagicMock

        from kiro_crew import approval_mode_policy as amp
        from kiro_crew import safety_override_grant as sog
        from kiro_crew.dashboard import approval_posture
        from kiro_crew.session_allocation import SessionAllocationService
        from kiro_crew.subagent_manager.turn_session import (
            approval_policy_of,
            parent_trust_revoked,
            yolo_session_of,
        )
        from kiro_crew.tool_permission import ParentPolicyAuto

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        state = SimpleNamespace(
            _slots={s.key: s for s in (_slot(SESSION, _trust=True), _slot(OTHER))}
        )
        # The reader the dashboard installs at boot (``chat_yolo.set_trust_reader``).
        monkeypatch.setattr(
            chat_yolo._store,
            "trust_of",
            lambda session: approval_posture.session_trust_writes_auto(state, session),
            raising=False,
        )
        assert chat_yolo.arm(SESSION, "chat-1-a") and chat_yolo.arm(OTHER, "chat-2-b")
        child = "subagent:c1"
        stored = {k: SimpleNamespace(approval_policy="auto") for k in (SESSION, OTHER, child)}
        boundary = SimpleNamespace(_sessions=stored, _owner=SimpleNamespace(_fold_key=lambda k: k))

        def read(key: str, **kw: str) -> str:
            return SessionAllocationService.get_approval_policy(boundary, key, **kw)

        lineage = ((SESSION, 0),)
        run = SimpleNamespace(
            id="c1",
            conversation_key=child,
            done=False,
            started=1.0,
            _session_sharing=False,
            _approval_lineage=lineage,
        )
        manager = SimpleNamespace(
            _agents={"c1": run},
            _sessions=SimpleNamespace(get_approval_policy=read, approval_revocation=lambda key: 0),
        )
        grant = ParentPolicyAuto(
            "auto",
            parent_trust_revoked(manager._sessions, lineage),
            session=yolo_session_of(lineage, SESSION),
        )

        sog._on_ceiling_invalidating()  # masked while the new ceiling resolves
        assert read(SESSION) == "auto", "a spawn from the chat keeps its Trust"
        assert approval_policy_of(manager, child) == "auto", "so does its sub-agent's spawn"
        assert await grant.offer(MagicMock()) is not None, "and the sub-agent's own call"
        assert read(OTHER) == "", "a chat whose auto is its YOLO alone still asks"
        monkeypatch.setattr(amp, "session_mode_permitted", lambda _m: False)
        assert read(SESSION) == "", "a Trust the policy does not permit keeps nothing"

    @pytest.mark.parametrize("re_derive", ["every_chat", "one_chat"])
    def test_a_re_derive_inside_the_mask_leaves_the_dedicated_childs_auto(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, re_derive: str  # noqa: F811
    ) -> None:
        """A re-derive runs while a permitting install masks the root chat's YOLO.

        ``every_chat``: another chat ends its YOLO and its change callback re-derives
        every chat. ``one_chat``: the root chat's own re-derive after a lowering
        (``slot_approval_seed.sync_session_policy``).
        """
        import itertools
        from unittest.mock import MagicMock

        from kiro_crew import safety_override_grant as sog
        from kiro_crew.dashboard.chat_api.slot_approval import sync_session_policies
        from kiro_crew.dashboard.slot_approval_seed import sync_session_policy
        from kiro_crew.dashboard.state_parts import dashboard_services
        from kiro_crew.session_allocation import SessionAllocationService as Store
        from kiro_crew.subagent_manager.turn_session import approval_policy_of

        _boot()
        chat_yolo.set_available(True)
        monkeypatch.setattr(so, "approval_mode_permitted", lambda _m: True)
        sog._push_yolo_policy()
        child = "subagent:c1"
        # The session store's own policy write, which stamps a write that leaves "auto".
        store = SimpleNamespace(
            _sessions={k: SimpleNamespace(approval_policy="auto") for k in (SESSION, OTHER, child)},
            _owner=SimpleNamespace(_fold_key=lambda k: k),
            _deps=SimpleNamespace(get_sel=MagicMock),
            _generation_key=lambda k: k,
            state=SimpleNamespace(
                approval_revocations={}, approval_revocation_clock=itertools.count(1)
            ),
        )
        sessions = SimpleNamespace(
            set_approval_policy=lambda key, policy: Store.set_approval_policy(store, key, policy),
            get_approval_policy=lambda key, **kw: Store.get_approval_policy(store, key, **kw),
            approval_revocation=lambda key: Store.approval_revocation(store, key),
        )
        root = _slot(SESSION)
        state = SimpleNamespace(_slots={s.key: s for s in (root, _slot(OTHER))}, sessions=sessions)
        state.is_yolo_active = lambda: dashboard_services.is_yolo_active(state)
        state.yolo_reaches = lambda s, channel_origin=False: dashboard_services.yolo_reaches(
            state, s, channel_origin=channel_origin
        )
        run = SimpleNamespace(
            id="c1",
            conversation_key=child,
            done=False,
            started=1.0,
            _session_sharing=False,
            _approval_lineage=((SESSION, 0),),
        )
        manager = SimpleNamespace(_agents={"c1": run}, _sessions=sessions)
        assert chat_yolo.arm(SESSION, "chat-1-a") and chat_yolo.arm(OTHER, "chat-2-b")
        sync_session_policies(state)
        assert approval_policy_of(manager, child) == "auto"

        sog._on_ceiling_invalidating()  # a permitting install masks both grants
        chat_yolo.end(OTHER)  # the other chat ends its YOLO meanwhile
        if re_derive == "every_chat":
            sync_session_policies(state)  # its change callback's re-derive, under the mask
        else:
            sync_session_policy(state, root)  # the root's own re-derive, under the mask
        assert approval_policy_of(manager, child) == "", "refused while masked"
        sog._push_yolo_policy()  # the install permits before the next watch tick
        assert approval_policy_of(manager, child) == "auto", "no revocation was left"
        assert sessions.get_approval_policy(SESSION) == "auto"
        assert sessions.get_approval_policy(OTHER) == "", "the chat whose YOLO ended asks"

    @pytest.mark.asyncio
    async def test_the_dashboard_boot_installs_the_chats_trust_read(
        self, home: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        """The boot installs the Trust read the mask consults, over the live slots."""
        from unittest.mock import AsyncMock

        from chat_test_helpers import _make_state

        from kiro_crew.dashboard import server as srv

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: home)
        monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
        monkeypatch.setattr(srv.chat, "restore_open_slots_async", AsyncMock(return_value=0))
        monkeypatch.setattr(srv.chat, "restore_recent_sessions_async", AsyncMock(return_value=0))
        monkeypatch.setattr(srv.slot_retention, "idle_slot_sweep_loop", AsyncMock())
        st = _make_state(home)
        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(
                restore_window_minutes=30,
                restore_sessions=True,
                idle_slot_sweep_days=0,
                surface_channel_sessions=False,
            )
        )
        await srv._restore_dashboard_sessions(st, cfg)

        reader = getattr(chat_yolo._store, "trust_of", None)
        assert reader is not None, "no Trust read installed at boot"
        st._slots["chat-1-a"] = _slot(SESSION, _trust=True)
        st._slots["chat-2-b"] = _slot(OTHER)
        assert reader(SESSION) and not reader(OTHER)
