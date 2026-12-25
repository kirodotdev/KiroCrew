"""Tests for _consolidate_cmd CLI function and session expire callback."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from default_data_home_helpers import default_data_home  # noqa: F401
from kind_label_helpers import label_answer


def _draining(mock_log):
    """A ``consolidate_now`` that leaves the tail empty, as the real one does.

    The real call repeats bounded passes until nothing is left, so the count the
    command re-reads afterwards is what says whether it got there.
    """

    async def _consolidate_now(_key: str) -> bool:
        mock_log.unconsolidated_count.return_value = 0
        return True

    return _consolidate_now


@pytest.fixture
def fake_vector_store():
    """The store the command opens, faked for the tests that fake its config."""
    with patch("kiro_crew.vector_memory.VectorMemoryStore") as store:
        yield store


@pytest.mark.usefixtures("fake_vector_store")
class TestConsolidateCmd:
    """Cover _consolidate_cmd paths in cli_knowledge.py."""

    def _make_session_file(self, tmp_path: Path, name: str = "test_session") -> Path:
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir(exist_ok=True)
        f = sessions_dir / f"{name}.jsonl"
        f.write_text('{"role":"user","content":"hi","ts":"2026-05-18T10:00:00"}\n')
        return sessions_dir

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_list_sessions(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        sessions_dir = self._make_session_file(tmp_path)
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 5

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key=None, consolidate_all=False)
        _consolidate_cmd(args)

        captured = capsys.readouterr()
        assert "test_session" in captured.out
        assert "5 messages" in captured.out

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_list_sessions_none_found(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir()
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 0

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key=None, consolidate_all=False)
        _consolidate_cmd(args)

        captured = capsys.readouterr()
        assert "No sessions with unconsolidated messages" in captured.out

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_all(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        sessions_dir = self._make_session_file(tmp_path, "sess1")
        self._make_session_file(tmp_path, "sess2")
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 3

        mock_consolidator = mock_consolidator_cls.return_value
        # consolidate_now drains the tail before it returns, so the count the
        # command reports from afterwards is zero. The command prints what the
        # transcript says rather than the call's flag — see the partial-drain
        # test below.
        mock_consolidator.consolidate_now = AsyncMock(side_effect=_draining(mock_log))

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key=None, consolidate_all=True)
        _consolidate_cmd(args)

        captured = capsys.readouterr()
        assert "Consolidating" in captured.out
        assert "done" in captured.out
        assert mock_sel.return_value.log_api_access.call_count >= 1

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_all_none_found(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir()
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 0

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key=None, consolidate_all=True)
        _consolidate_cmd(args)

        captured = capsys.readouterr()
        assert "No sessions with unconsolidated messages" in captured.out

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_single_session(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        sessions_dir = self._make_session_file(tmp_path)
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 7

        mock_consolidator = mock_consolidator_cls.return_value
        mock_consolidator.consolidate_now = AsyncMock(side_effect=_draining(mock_log))

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key="test_session", consolidate_all=False)
        _consolidate_cmd(args)

        captured = capsys.readouterr()
        assert "Consolidating session: test_session" in captured.out
        assert "done" in captured.out
        mock_sel.return_value.log_api_access.assert_called_with(
            caller="cli",
            operation="consolidate",
            outcome="allowed",
            source="cli",
            resources="test_session",
        )

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_reports_a_remainder_instead_of_done(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        """A drain that stops short must not be reported as a completed pass.

        This process exits when the command returns — no idle sweep follows it —
        so ``done`` over a surviving tail is the last word on messages nothing
        has read.
        """
        sessions_dir = self._make_session_file(tmp_path)
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 40

        mock_consolidator = mock_consolidator_cls.return_value
        mock_consolidator.consolidate_now = AsyncMock(return_value=True)

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key="test_session", consolidate_all=False)
        with pytest.raises(SystemExit) as exit_info:
            _consolidate_cmd(args)

        assert exit_info.value.code == 1
        captured = capsys.readouterr()
        assert "test_session: partially consolidated, 40 message(s) remain" in captured.err
        assert "done" not in captured.out
        assert "Done." not in captured.out

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_single_no_messages(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        sessions_dir = self._make_session_file(tmp_path)
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 0

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key="test_session", consolidate_all=False)
        _consolidate_cmd(args)

        captured = capsys.readouterr()
        assert "no unconsolidated messages, skipping" in captured.out


class TestGatewayExpireWiring:
    """Verify on_session_expire attribute is settable on a real SessionManager."""

    def test_session_expire_wiring_on_real_instance(self):
        """A real SessionManager instance accepts on_session_expire assignment."""
        from kiro_crew.session import SessionManager

        cfg = MagicMock()
        cfg.session.pool_size = 0
        cfg.session.pool_agent = ""
        cfg.session.pool_ttl_secs = 0
        sm = SessionManager(cfg, provider_factory=MagicMock())

        callback = MagicMock()
        sm.on_session_expire = callback
        assert sm.on_session_expire is callback


@pytest.mark.usefixtures("fake_vector_store")
class TestConsolidateCmdExceptionPath:
    """Cover the exception path in _consolidate_cmd's _run loop."""

    def _make_session_file(self, tmp_path, name="test_session"):
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir(exist_ok=True)
        f = sessions_dir / f"{name}.jsonl"
        f.write_text('{"role":"user","content":"hi","ts":"2026-05-18T10:00:00"}\n')
        return sessions_dir

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_single_exception_logged(
        self,
        mock_cfg_cls,
        mock_log_cls,
        mock_consolidator_cls,
        mock_mem_cls,
        mock_sess_cls,
        mock_skills_cls,
        mock_sel,
        tmp_path,
        capsys,
    ):
        """When consolidate_now raises, the exception is caught and logged."""
        sessions_dir = self._make_session_file(tmp_path)
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 5

        mock_consolidator = mock_consolidator_cls.return_value
        mock_consolidator.consolidate_now = AsyncMock(side_effect=RuntimeError("LLM down"))

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key="test_session", consolidate_all=False)
        with pytest.raises(SystemExit) as exit_info:
            _consolidate_cmd(args)

        assert exit_info.value.code == 1
        captured = capsys.readouterr()
        assert "Consolidating session: test_session" in captured.out
        assert "done" not in captured.out
        assert "Done." not in captured.out
        # One line naming the key and the exception type; the message itself
        # can carry transcript text, so it stays out of the terminal.
        failure_lines = [line for line in captured.err.splitlines() if "test_session" in line]
        assert failure_lines == ["  test_session: failed (RuntimeError)"]
        assert "LLM down" not in captured.err

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_all_reports_each_failed_key_and_exits_1(
        self, mock_cfg_cls, mock_log_cls, mock_consolidator_cls,
        mock_mem_cls, mock_sess_cls, mock_skills_cls, mock_sel,
        tmp_path, capsys,
    ):
        """One failed key in an --all run is named on stderr and fails the run.

        The keys that finish keep their ``done`` line on stdout, and the loop
        still reaches every key after the failure.
        """
        sessions_dir = self._make_session_file(tmp_path, "good")
        self._make_session_file(tmp_path, "bad")
        self._make_session_file(tmp_path, "later")
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        remaining = {"good": 3, "bad": 3, "later": 3}
        mock_log.unconsolidated_count.side_effect = lambda key: remaining[key]

        async def _consolidate_now(key: str) -> bool:
            if key == "bad":
                raise RuntimeError("secret transcript text")
            remaining[key] = 0
            return True

        mock_consolidator = mock_consolidator_cls.return_value
        mock_consolidator.consolidate_now = AsyncMock(side_effect=_consolidate_now)

        from kiro_crew.cli import _consolidate_cmd

        args = argparse.Namespace(session_key=None, consolidate_all=True)
        with pytest.raises(SystemExit) as exit_info:
            _consolidate_cmd(args)

        assert exit_info.value.code == 1
        captured = capsys.readouterr()
        assert "  good: done ✓" in captured.out
        assert "  later: done ✓" in captured.out
        assert "  bad: failed (RuntimeError)" in captured.err
        assert "1 session(s) did not finish consolidating." in captured.err
        assert "secret transcript text" not in captured.err + captured.out

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    @pytest.mark.usefixtures("default_data_home")
    def test_consolidate_finished_and_skipped_keys_exit_0(
        self, mock_cfg_cls, mock_log_cls, mock_consolidator_cls,
        mock_mem_cls, mock_sess_cls, mock_skills_cls, mock_sel,
        tmp_path, capsys,
    ):
        """A key that finishes and a key with nothing to do keep today's output."""
        sessions_dir = self._make_session_file(tmp_path, "good")
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 3
        mock_consolidator = mock_consolidator_cls.return_value
        mock_consolidator.consolidate_now = AsyncMock(side_effect=_draining(mock_log))

        from kiro_crew.cli import _consolidate_cmd

        _consolidate_cmd(argparse.Namespace(session_key="good", consolidate_all=False))
        _consolidate_cmd(argparse.Namespace(session_key="empty", consolidate_all=False))

        captured = capsys.readouterr()
        assert "  good: done ✓" in captured.out
        assert "  empty: no unconsolidated messages, skipping" in captured.out
        assert captured.out.count("Done. Check ~/.kiro/crew/skills/auto/ for new skills.") == 2
        assert captured.err == ""

    @patch("kiro_crew.cli.sel")
    @patch("kiro_crew.cli.SkillsLoader")
    @patch("kiro_crew.cli.SessionManager")
    @patch("kiro_crew.cli.MemoryStore")
    @patch("kiro_crew.cli.HistoryConsolidator")
    @patch("kiro_crew.cli.ConversationLog")
    @patch("kiro_crew.cli.KiroCrewConfig")
    def test_consolidate_sensitive_session_skip_exits_0(
        self, mock_cfg_cls, mock_log_cls, mock_consolidator_cls,
        mock_mem_cls, mock_sess_cls, mock_skills_cls, mock_sel,
        tmp_path, capsys,
    ):
        """consolidate_now's deliberate sensitive-session skip is a skip, not a failure.

        It returns True and leaves the tail, so the remainder alone cannot tell
        it from a stalled drain; a rerun never changes it, so exit 1 here would
        fail every later run.
        """
        sessions_dir = self._make_session_file(tmp_path, "secretive")
        mock_cfg_cls.load.return_value = MagicMock()
        mock_log = mock_log_cls.return_value
        mock_log._dir = sessions_dir
        mock_log.unconsolidated_count.return_value = 4
        mock_log._read_messages.return_value = [
            {"role": "tool", "content": "fs_read ~/.ssh/config"},
        ]
        mock_consolidator = mock_consolidator_cls.return_value
        mock_consolidator.consolidate_now = AsyncMock(return_value=True)

        from kiro_crew.cli import _consolidate_cmd

        _consolidate_cmd(argparse.Namespace(session_key="secretive", consolidate_all=False))

        captured = capsys.readouterr()
        assert "  secretive: sensitive session, skipping (4 message(s) left)" in captured.out
        assert "Done." in captured.out
        assert captured.err == ""


class TestExpireIdleSelFailure:
    """Cover the SEL failure path in session.py _expire_idle."""

    @patch("kiro_crew.session.sel")
    @patch("kiro_crew.session.Stats")
    def test_expire_idle_sel_failure_still_resets(self, mock_stats, mock_sel):
        """When sel().log_api_access raises, the session is still reset."""
        import time as _time
        from types import SimpleNamespace

        from kiro_crew.session import SessionManager, _Session

        cfg = MagicMock()
        cfg.session.pool_size = 0
        cfg.session.pool_agent = ""
        cfg.session.pool_ttl_secs = 0
        sm = SessionManager(cfg, provider_factory=MagicMock())

        mock_sel.return_value.log_api_access.side_effect = RuntimeError("SEL broken")
        callback = MagicMock()
        sm.on_session_expire = callback

        provider = SimpleNamespace(
            shutdown=AsyncMock(),
            context_usage_pct=lambda: 0.0,
            tool_search_settings=None,
            work_scratch_dir=None,
        )
        sess = _Session(provider=provider, last_used=_time.monotonic() - 9999)
        sm._sessions["expired-sel"] = sess

        import asyncio

        asyncio.run(sm._expire_idle(60))

        # The real reset ran: the entry left the map.
        assert "expired-sel" not in sm._sessions
        callback.assert_not_called()


@pytest.mark.usefixtures("fake_vector_store")
def test_refused_consolidation_cli_does_not_claim_zero_spend(capsys):
    from kiro_crew.cli import _consolidate_cmd

    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SkillsLoader"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.MemoryStore"),
        patch("kiro_crew.cli.KiroCrewConfig"),
        patch("kiro_crew.cli.build_provider_factory"),
        patch("kiro_crew.cli.ConversationLog") as log,
        patch("kiro_crew.cli.HistoryConsolidator") as consolidator,
    ):
        log.return_value.unconsolidated_count.return_value = 3
        consolidator.return_value.consolidate_now = AsyncMock(return_value=False)
        with pytest.raises(SystemExit) as exit_info:
            _consolidate_cmd(argparse.Namespace(session_key="test_session", consolidate_all=False))
    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "test_session: no completed pass recorded" in captured.err
    assert "nothing ran" not in output
    assert "done" not in output


def test_the_store_is_closed_when_a_key_fails(fake_vector_store):
    """The command closes the store it opened, on the exit-1 path too."""
    from kiro_crew.cli import _consolidate_cmd

    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SkillsLoader"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.MemoryStore"),
        patch("kiro_crew.cli.KiroCrewConfig"),
        patch("kiro_crew.cli.build_provider_factory"),
        patch("kiro_crew.cli.ConversationLog") as log,
        patch("kiro_crew.cli.HistoryConsolidator") as consolidator,
    ):
        log.return_value.unconsolidated_count.return_value = 3
        consolidator.return_value.consolidate_now = AsyncMock(side_effect=RuntimeError("down"))
        with pytest.raises(SystemExit):
            _consolidate_cmd(argparse.Namespace(session_key="test_session", consolidate_all=False))
    fake_vector_store.return_value.close.assert_called_once_with()


def test_an_ollama_backend_binds_the_store_with_no_model_file(fake_vector_store):
    """An Ollama server makes the vectors, so the pass's store embeds with no model file."""
    from kiro_crew import embeddings
    from kiro_crew.cli import _consolidate_cmd

    fake_vector_store.return_value.embed_fn = None
    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SkillsLoader"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.MemoryStore"),
        patch("kiro_crew.cli.KiroCrewConfig"),
        patch("kiro_crew.cli.build_provider_factory"),
        patch("kiro_crew.cli.ConversationLog") as log,
        patch("kiro_crew.cli.HistoryConsolidator") as consolidator,
        patch("kiro_crew.embeddings.model_file_present", return_value=False),
        patch("kiro_crew.embeddings.ollama_backend_selected", return_value=True),
    ):
        log.return_value.unconsolidated_count.return_value = 3
        consolidator.return_value.consolidate_now = AsyncMock(
            side_effect=_draining(log.return_value)
        )
        _consolidate_cmd(argparse.Namespace(session_key="test_session", consolidate_all=False))
    assert fake_vector_store.return_value.embed_fn is embeddings.make_sync_embed_fn()


def _peer_run(consolidate_now, live, counts):
    """Run ``kirocrew consolidate test_session`` with a peer's lease read as *live*.

    *live* gives one liveness answer per lease read and *counts* one tail count
    per read; returns the exit code.
    """
    from kiro_crew.cli import _consolidate_cmd

    exit_code = 0
    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SkillsLoader"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.MemoryStore"),
        patch("kiro_crew.cli.KiroCrewConfig"),
        patch("kiro_crew.cli.build_provider_factory"),
        patch("kiro_crew.cli._PEER_LEASE_POLL_SECS", 0),
        patch("kiro_crew.cli._lease_holder_is_live", side_effect=live),
        patch("kiro_crew.cli.ConversationLog") as log,
        patch("kiro_crew.cli.HistoryConsolidator") as consolidator,
    ):
        log.return_value.unconsolidated_count.side_effect = counts
        log.return_value.get_metadata.return_value = {"consolidation_lease_pid": 4242}
        consolidator.return_value.consolidate_now = consolidate_now
        try:
            _consolidate_cmd(argparse.Namespace(session_key="test_session", consolidate_all=False))
        except SystemExit as exc:
            exit_code = exc.code
    return exit_code


@pytest.mark.usefixtures("fake_vector_store")
def test_a_session_a_peer_consolidated_exits_0(capsys):
    """A pass refused while another process held the lease, which then drained
    the session, is nothing left to do, not a failure."""
    consolidate_now = AsyncMock(return_value=False)
    code = _peer_run(consolidate_now, live=[True, True, False], counts=[3, 0])

    captured = capsys.readouterr()
    assert code == 0
    assert "another Kiro Crew process is consolidating this session" in captured.out
    assert "test_session: consolidated by another Kiro Crew process" in captured.out
    assert captured.err == ""
    consolidate_now.assert_awaited_once()


@pytest.mark.usefixtures("fake_vector_store")
def test_a_peer_that_finished_before_the_lease_read_still_exits_0(capsys):
    consolidate_now = AsyncMock(return_value=False)
    code = _peer_run(consolidate_now, live=[False], counts=[3, 0])

    captured = capsys.readouterr()
    assert code == 0
    assert "waiting" not in captured.out
    assert "test_session: consolidated by another Kiro Crew process" in captured.out
    assert captured.err == ""


@pytest.mark.usefixtures("fake_vector_store")
def test_a_remainder_a_peer_left_gets_one_more_pass(capsys):
    consolidate_now = AsyncMock(side_effect=[False, True])
    code = _peer_run(consolidate_now, live=[True, False], counts=[5, 2, 0])

    captured = capsys.readouterr()
    assert code == 0
    assert "test_session: done ✓" in captured.out
    assert consolidate_now.await_count == 2


@pytest.mark.usefixtures("fake_vector_store")
def test_a_retry_that_loses_to_a_peer_which_drains_the_rest_exits_0(capsys):
    consolidate_now = AsyncMock(side_effect=[False, False])
    code = _peer_run(consolidate_now, live=[True, False, True, False], counts=[5, 2, 0])

    captured = capsys.readouterr()
    assert code == 0
    assert "test_session: consolidated by another Kiro Crew process" in captured.out
    assert captured.err == ""
    assert consolidate_now.await_count == 2


@pytest.mark.usefixtures("fake_vector_store")
def test_a_refusal_with_no_peer_and_a_tail_still_exits_1(capsys):
    consolidate_now = AsyncMock(return_value=False)
    code = _peer_run(consolidate_now, live=[False], counts=[3, 3])

    captured = capsys.readouterr()
    assert code == 1
    assert "test_session: no completed pass recorded" in captured.err
    consolidate_now.assert_awaited_once()


def _consolidate_with_reply(key: str, reply: dict) -> None:
    """Run ``kirocrew consolidate <key>`` over a two-row transcript; the model answers *reply*."""
    from kiro_crew import history as history_mod
    from kiro_crew.cli import _consolidate_cmd
    from kiro_crew.history import ConversationLog, HistoryConsolidator

    log = ConversationLog()
    log.init()
    with history_mod.allow_on_loop_persist():
        log.append(key, "user", "Always run the linter before you commit.")
        log.append(key, "assistant", "Understood.")

    async def answer(prompt: str, **_: object) -> dict:
        return label_answer(prompt) or reply

    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.build_provider_factory"),
        patch.object(HistoryConsolidator, "_call_llm", AsyncMock(side_effect=answer)),
    ):
        _consolidate_cmd(argparse.Namespace(session_key=key, consolidate_all=False))


def test_cli_pass_stores_the_lesson_and_fact_the_reply_extracts():
    """The CLI pass keeps the lesson and the fact it extracts, as the gateway's does.

    Without a vector store a pass drops the lessons and structured facts it
    extracts while it still marks the span consolidated.
    """
    from kiro_crew.vector_memory import VectorMemoryStore

    _consolidate_with_reply(
        "cli-lessons-and-facts",
        {
            "history_entry": "Agreed to lint before committing.",
            "lessons": [{"rule": "Run the linter before every commit", "category": "tool"}],
            "semantic": [{"key": "project.alpha.status", "value": "shipping", "confidence": 1.0}],
        },
    )

    store = VectorMemoryStore()
    store.init()
    try:
        keys = {row["key"] for row in store.get_all_semantic()}
        lessons = store.get_lessons()
    finally:
        store.close()
    assert "project.alpha.status" in keys
    assert len(lessons) == 1
    assert "Run the linter before every commit" in lessons[0]["value_json"]


def test_cli_pass_on_a_migrated_install_leaves_the_markdown_files_alone():
    """``memory.migrated`` reaches the CLI pass, as it reaches the gateway's.

    Otherwise a migrated install's CLI pass rewrites preferences.md from the same
    reply it files as facts, which the gateway's pass for that span never does.
    """
    from kiro_crew.config import config_path
    from kiro_crew.memory import MemoryStore

    config_path().write_text(json.dumps({"memory": {"migrated": True}}), encoding="utf-8")

    _consolidate_with_reply(
        "cli-migrated",
        {
            "history_entry": "Agreed to lint before committing.",
            "preferences_update": "# User Preferences\n\n- Lint before every commit\n",
        },
    )

    assert "Lint before every commit" not in MemoryStore().read_preferences()


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


#: Per case: the transcript's two rows, the command's outcome line for the key, its exit code.
_OFF_LOOP_CASES = {
    "a sensitive session is skipped": (
        [("user", "Read my ssh key."), ("tool", "cat /home/u/.ssh/id_ed25519")],
        "sensitive session, skipping (2 message(s) left)",
        0,
    ),
    "a pass that moves nothing leaves a remainder": (
        [("user", "Always run the linter before you commit."), ("assistant", "Understood.")],
        "partially consolidated, 2 message(s) remain",
        1,
    ),
}


@pytest.mark.usefixtures("fake_vector_store")
@pytest.mark.parametrize("case", sorted(_OFF_LOOP_CASES))
def test_consolidate_reads_the_transcript_off_the_event_loop(case, monkeypatch, capsys):
    """``kirocrew consolidate`` reads the transcript in worker threads, never on its loop.

    The command runs under ``asyncio.run``. On the loop a transcript read's retry
    over a transient ``OSError`` cannot pause, so on Windows a sharing violation
    while another process rewrites the session's metadata line fails every attempt,
    and the session fails with ``failed (PermissionError)``. The sensitive session
    takes the counts, the pre-check in ``consolidate_now`` and the post-drain check;
    a pass that moves nothing adds the count after it. Both outcome lines stay as
    they were.
    """
    from kiro_crew.cli import _consolidate_cmd
    from kiro_crew.history import ConversationLog, HistoryConsolidator

    rows, line, code = _OFF_LOOP_CASES[case]
    key = "cli-off-loop"
    log = ConversationLog()
    log.init()
    for role, content in rows:
        log.append(key, role, content)
    reads: list[tuple[str, bool]] = []

    def _spy(name: str) -> None:
        real = getattr(ConversationLog, name)

        def _read(self, *args, **kwargs):
            reads.append((name, _on_loop()))
            return real(self, *args, **kwargs)

        monkeypatch.setattr(ConversationLog, name, _read)

    for name in ("_count_messages", "_read_metadata", "_read_messages"):
        _spy(name)
    monkeypatch.setattr(HistoryConsolidator, "_consolidate", AsyncMock(return_value=None))
    exit_code = 0
    with (
        patch("kiro_crew.cli.sel"),
        patch("kiro_crew.cli.SessionManager"),
        patch("kiro_crew.cli.build_provider_factory"),
    ):
        try:
            _consolidate_cmd(argparse.Namespace(session_key=key, consolidate_all=False))
        except SystemExit as exc:
            exit_code = exc.code

    captured = capsys.readouterr()
    assert f"  {key}: {line}" in captured.out + captured.err
    assert exit_code == code
    assert {name for name, _ in reads} >= {"_count_messages", "_read_metadata", "_read_messages"}
    assert [name for name, on_loop in reads if on_loop] == [], "a transcript read ran on the loop"
