"""A fresh native session that never received its history must not survive a restart.

After a discard recovery the next turn claims a fresh native session whose
sid is mapped at creation, while the "history still owed" debt
(``first_turn_history_owed``) lives only in memory. kiro-cli is safe because
``SessionMap.get`` prunes a sid whose ``.jsonl`` holds no turn. Every other
backend's sid has no transcript this process can stat, so after a restart a
successful ``session/load`` on the unused session would run the next turn with
no history. The debt is mirrored onto the map as the sid's unlanded marker,
which ``get`` honours for those backends.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.types import ACP_BACKEND_KAS, PROVIDER_LABEL_DEFAULT
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session_map import UNLANDED_SID_FIELD, SessionMap, canonical_key

KEY = "dashboard:chat-1-abc"


@pytest.fixture()
def map_dir(tmp_path):
    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        yield tmp_path


def _restart(sm: SessionMap) -> SessionMap:
    """Persist *sm* and load a fresh map from the same file, as a restart does."""
    sm.flush()
    return SessionMap()


def _kas_label() -> str:
    from kiro_crew.providers.acp import AcpProvider, provider_label

    p = MagicMock(spec=AcpProvider)
    p.client = MagicMock()
    p.client.backend = ACP_BACKEND_KAS
    label = provider_label(p)
    assert label != PROVIDER_LABEL_DEFAULT
    return label


class TestSessionMapUnlandedSid:
    def test_marked_sid_is_refused_after_restart(self, map_dir):
        sm = SessionMap()
        sm.set(KEY, "sid-fresh", provider=_kas_label())
        assert sm.mark_sid_unlanded(KEY, "sid-fresh") is True

        sm2 = _restart(sm)
        assert sm2.get(KEY) is None
        # Refused, not repaired: the entry and its marker stay, so a later
        # write-back of the same sid is still refused.
        entry = sm2._data.get(canonical_key(KEY)) or {}
        assert entry.get("sid") == "sid-fresh"
        assert entry.get(UNLANDED_SID_FIELD) == "sid-fresh"
        assert sm2.get(KEY) is None

    def test_unmarked_sid_still_resumes(self, map_dir):
        sm = SessionMap()
        sm.set(KEY, "sid-landed", provider=_kas_label())
        assert _restart(sm).get(KEY) == "sid-landed"

    def test_cleared_marker_resumes(self, map_dir):
        sm = SessionMap()
        sm.set(KEY, "sid-fresh", provider=_kas_label())
        sm.mark_sid_unlanded(KEY, "sid-fresh")
        assert sm.clear_sid_unlanded(KEY) is True
        assert _restart(sm).get(KEY) == "sid-fresh"

    def test_mark_refuses_a_sid_the_entry_does_not_hold(self, map_dir):
        sm = SessionMap()
        sm.set(KEY, "sid-current", provider=_kas_label())
        assert sm.mark_sid_unlanded(KEY, "sid-other") is False
        assert sm.mark_sid_unlanded("dashboard:missing", "sid-current") is False
        assert sm.get(KEY) == "sid-current"

    def test_a_new_sid_does_not_inherit_the_marker(self, map_dir):
        sm = SessionMap()
        label = _kas_label()
        sm.set(KEY, "sid-old", provider=label)
        sm.mark_sid_unlanded(KEY, "sid-old")
        sm.set(KEY, "sid-new", provider=label)
        assert UNLANDED_SID_FIELD not in sm._data[canonical_key(KEY)]
        assert _restart(sm).get(KEY) == "sid-new"

    def test_rewriting_the_same_sid_keeps_the_marker(self, map_dir):
        """``close_all`` writes every live sid back at shutdown; that write must
        not erase the marker for the sid it rewrites."""
        sm = SessionMap()
        label = _kas_label()
        sm.set(KEY, "sid-fresh", provider=label)
        sm.mark_sid_unlanded(KEY, "sid-fresh")
        sm.set(KEY, "sid-fresh", provider=label, cwd="/tmp/ws")
        assert _restart(sm).get(KEY) is None

    @pytest.mark.asyncio
    async def test_marker_is_on_disk_once_aflush_returns_on_the_loop(self, map_dir):
        """On the event loop ``_save`` only schedules a debounced flush; the turn
        awaits ``aflush`` after arming. Read the file with a fresh map, as a
        crash-restart would, once that await returns."""
        sm = SessionMap()
        sm.set(KEY, "sid-fresh", provider=_kas_label())
        await sm.aflush()  # the sid is already on disk, as for a prewarmed session
        assert SessionMap().get(KEY) == "sid-fresh"
        assert sm.mark_sid_unlanded(KEY, "sid-fresh") is True
        await sm.aflush()
        assert SessionMap().get(KEY) is None


def _acp_provider(sid: str, backend: str):
    from kiro_crew.providers.acp import AcpProvider

    p = MagicMock(spec=AcpProvider)
    p.shutdown = AsyncMock()
    p.context_usage_pct = MagicMock(return_value=0.0)
    p.cwd = "/tmp/test"
    p.client = MagicMock()
    p.client._session_id = sid
    p.client.backend = backend
    return p


class TestFirstTurnDebtSurvivesRestart:
    @pytest.mark.asyncio
    async def test_owed_history_refuses_the_fresh_sid_after_close_all(self, map_dir):
        from kiro_crew.session import SessionManager, _Session

        mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
        provider = _acp_provider("sid-fresh", ACP_BACKEND_KAS)
        mgr._sessions[KEY] = _Session(provider=provider)
        mgr._session_map.set(KEY, "sid-fresh", provider=_kas_label())

        assert mgr.mark_first_turn_history_owed(KEY) is True
        await mgr.close_all()  # writes the live sid back, as a graceful restart does

        assert _restart(mgr._session_map).get(KEY) is None

    @pytest.mark.asyncio
    async def test_a_live_lookup_does_not_erase_the_marker(self, map_dir):
        """A ``get`` while the debt is owed (an export resolving the sid mid-turn)
        must not drop the marker, or ``close_all``'s write-back of the same sid
        would make it resumable after the restart."""
        from kiro_crew.session import SessionManager, _Session

        mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
        provider = _acp_provider("sid-fresh", ACP_BACKEND_KAS)
        mgr._sessions[KEY] = _Session(provider=provider)
        mgr._session_map.set(KEY, "sid-fresh", provider=_kas_label())

        mgr.mark_first_turn_history_owed(KEY)
        assert mgr._session_map.get(KEY) is None
        await mgr.close_all()

        assert _restart(mgr._session_map).get(KEY) is None

    @pytest.mark.asyncio
    async def test_settled_history_resumes_the_sid_after_close_all(self, map_dir):
        from kiro_crew.session import SessionManager, _Session

        mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
        provider = _acp_provider("sid-fresh", ACP_BACKEND_KAS)
        mgr._sessions[KEY] = _Session(provider=provider)
        mgr._session_map.set(KEY, "sid-fresh", provider=_kas_label())

        mgr.mark_first_turn_history_owed(KEY)
        assert mgr.consume_first_turn_history_owed(KEY) is True
        await mgr.close_all()

        assert _restart(mgr._session_map).get(KEY) == "sid-fresh"


class TestAnsweredFirstTurnOnKas:
    """A restart that cuts a fresh chat's first turn after KAS answered it keeps the session.

    KAS keeps a prompt it has answered, so the marker goes at the first answer and the
    resumed chat loads the session that holds the prompt and its tool calls.
    """

    def _manager(self, *, kas: bool = True):
        from kiro_crew.session import SessionManager, _Session

        mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
        provider = _acp_provider("sid-fresh", ACP_BACKEND_KAS)
        provider.is_kas_backend = kas
        mgr._sessions[KEY] = _Session(provider=provider)
        mgr._session_map.set(KEY, "sid-fresh", provider=_kas_label())
        assert mgr.mark_first_turn_history_owed(KEY) is True
        return mgr

    @pytest.mark.asyncio
    async def test_an_answered_first_turn_resumes_its_sid_after_close_all(self, map_dir):
        mgr = self._manager()

        assert mgr.note_first_turn_history_held(KEY) is True
        # The in-memory debt keeps its own settle rules for this process.
        assert mgr.first_turn_history_owed_pending(KEY) is True
        await mgr.close_all()

        assert _restart(mgr._session_map).get(KEY) == "sid-fresh"

    @pytest.mark.asyncio
    async def test_a_provider_not_on_kas_keeps_the_marker(self, map_dir):
        mgr = self._manager(kas=False)

        assert mgr.note_first_turn_history_held(KEY) is False
        await mgr.close_all()

        assert _restart(mgr._session_map).get(KEY) is None

    @pytest.mark.asyncio
    async def test_a_live_sid_the_map_does_not_name_keeps_the_marker(self, map_dir):
        mgr = self._manager()
        mgr._sessions[KEY].provider.client._session_id = "sid-other"

        assert mgr.note_first_turn_history_held(KEY) is False
        assert _restart(mgr._session_map).get(KEY) is None

    def test_nothing_to_drop_answers_false(self, map_dir):
        mgr = self._manager()
        assert mgr.consume_first_turn_history_owed(KEY) is True

        assert mgr.note_first_turn_history_held(KEY) is False
        assert mgr.note_first_turn_history_held("dashboard:missing") is False


class TestFirstAnswerDropsTheMarker:
    """The turn tells the manager at its first answer, once, and only when it carried the history."""

    def _turn(self, *, assembled: bool):
        from types import SimpleNamespace

        sessions = MagicMock()
        return SimpleNamespace(
            _on_consumed=None,
            _on_irreversibly_consumed=None,
            _irreversible_consumption_reported=False,
            _consumed_reported=True,
            _first_turn_history_assembled=assembled,
            _waiting_on_you_shown=None,
            slot=SimpleNamespace(key="chat-1-abc"),
            session_key=KEY,
            state=SimpleNamespace(sessions=sessions),
        )

    @pytest.mark.asyncio
    async def test_the_first_answer_of_a_history_turn_tells_the_manager_once(self):
        from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed

        turn = self._turn(assembled=True)
        await _report_consumed(turn, irreversible=True)
        await _report_consumed(turn, irreversible=True)

        turn.state.sessions.note_first_turn_history_held.assert_called_once_with(KEY)

    @pytest.mark.asyncio
    async def test_a_dropped_marker_reaches_disk_before_the_answer_is_shown(self):
        from unittest.mock import AsyncMock

        from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed

        dropped = self._turn(assembled=True)
        dropped.state.sessions.note_first_turn_history_held.return_value = True
        dropped.state.sessions.aflush = AsyncMock()
        await _report_consumed(dropped, irreversible=True)
        kept = self._turn(assembled=True)
        kept.state.sessions.note_first_turn_history_held.return_value = False
        kept.state.sessions.aflush = AsyncMock()
        await _report_consumed(kept, irreversible=True)

        dropped.state.sessions.aflush.assert_awaited_once_with()
        kept.state.sessions.aflush.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_write_does_not_fail_the_answered_turn(self):
        from unittest.mock import AsyncMock, MagicMock

        from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed

        turn = self._turn(assembled=True)
        turn.state.sessions.note_first_turn_history_held.return_value = True
        turn.state.sessions.aflush = AsyncMock(side_effect=OSError("disk full"))
        turn._on_irreversibly_consumed = MagicMock(return_value=None)
        turn._on_consumed = MagicMock()
        turn._consumed_reported = False
        await _report_consumed(turn, irreversible=True)

        turn.state.sessions.aflush.assert_awaited_once_with()
        turn._on_irreversibly_consumed.assert_called_once_with()
        turn._on_consumed.assert_called_once_with(True)

    @pytest.mark.asyncio
    async def test_a_turn_that_carried_no_history_tells_nothing(self):
        from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed

        no_history = self._turn(assembled=False)
        await _report_consumed(no_history, irreversible=True)
        not_an_answer = self._turn(assembled=True)
        await _report_consumed(not_an_answer, irreversible=False)

        no_history.state.sessions.note_first_turn_history_held.assert_not_called()
        not_an_answer.state.sessions.note_first_turn_history_held.assert_not_called()


def test_may_resume_reads_the_marker_from_memory_under_either_key(monkeypatch) -> None:
    """The event loop's reader: the entry decides, an alias key too, and no file is read."""
    from kiro_crew import session_map as module
    from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS
    from kiro_crew.session_map import SessionMap

    saved = SessionMap()
    monkeypatch.setattr(module, "_kiro_sessions_dir", lambda: pytest.fail("read a file"))
    keys = ("dashboard:chat-1", "dashboard:dashboard_chat-1")
    assert [saved.may_resume(key) for key in keys] == [False, False]
    saved.set("dashboard:chat-1", "sid-1", provider=PROVIDER_LABEL_KAS)
    assert [saved.may_resume(key) for key in keys] == [True, True]
    assert saved.mark_sid_unlanded("dashboard:chat-1", "sid-1")
    assert [saved.may_resume(key) for key in keys] == [False, False]
    saved.set("dashboard:chat-1", "sid-2", provider=PROVIDER_LABEL_KAS)
    assert saved.may_resume("dashboard:chat-1")
    saved.clear_sid("dashboard:chat-1")
    assert [saved.may_resume(key) for key in keys] == [False, False]
