"""A ceiling install never lets a chat's own (per-chat) YOLO "auto" through.

While a new approval-policy ceiling resolves, and after a deny ends the grant,
the stored "auto" a chat's own YOLO wrote is refused for that chat, its
dedicated sub-agents and sub-agents on its shared runtime; a live grant keeps it.
Split from ``test_chat_yolo`` (file line cap); its fixtures and helpers are reused.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_chat_yolo import OTHER, SESSION, _boot, home  # noqa: F401  (home: fixture)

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
        monkeypatch.setattr(so, "resolve_configured_duration", lambda: (60, False))
        _boot()
        chat_yolo.set_available(True)
        assert chat_yolo.arm(SESSION, "chat-1-a")
        _stored, read = self._stored_auto(home, [SESSION])
        # A change callback that re-derives at once, as ``sync_session_policies`` would.
        chat_yolo.set_change_callback(lambda: chat_yolo.mark_synced(chat_yolo.take_unsynced()))
        now[0] += 61  # the lapse is first seen by this read
        assert read(SESSION) == ""
