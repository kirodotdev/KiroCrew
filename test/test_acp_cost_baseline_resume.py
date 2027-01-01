"""The per-turn cost baseline across a process restart and a session restore.

The claude harness restores a resumed session's cost ledger from its own
transcript, so after ``session/load`` its session-cumulative ``cost`` carries
the session's whole lifetime spend. These tests pin that the first reading after
a restore is never billed as new spend: a baseline measured on the same session
is kept across an adapter-process restart, and a client that has no baseline for
the restored session adopts the first reading instead of billing it.
"""

import logging
import math
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import AcpPromptStats
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# ── AcpPromptStats: begin / restore / apply ──────────────────────────────


class TestBaselineRules:
    def test_begin_starts_a_known_zero_baseline(self):
        stats = AcpPromptStats(cost_session_usd=4.0, cost_baseline_unknown=True)
        stats.begin_cost_session("s1")
        stats.apply_cost_cumulative(0.02)
        assert math.isclose(stats.cost_usd, 0.02)

    def test_restore_of_the_same_session_keeps_the_baseline(self):
        stats = AcpPromptStats()
        stats.begin_cost_session("s1")
        stats.apply_cost_cumulative(5.00)
        stats = stats.carry_over()
        stats.restore_cost_session("s1")
        stats.apply_cost_cumulative(5.03)
        assert math.isclose(stats.cost_usd, 0.03)

    def test_restore_without_a_baseline_adopts_the_first_reading(self, caplog):
        stats = AcpPromptStats()
        stats.restore_cost_session("s1")
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.types"):
            stats.apply_cost_cumulative(5.00)
        assert stats.cost_usd == 0.0
        assert math.isclose(stats.cost_session_usd, 5.00)
        assert "restored session s1" in caplog.text
        stats.apply_cost_cumulative(5.04)
        assert math.isclose(stats.cost_usd, 0.04)

    def test_restore_of_another_session_does_not_reuse_the_baseline(self):
        stats = AcpPromptStats()
        stats.begin_cost_session("s1")
        stats.apply_cost_cumulative(1.00)
        stats = stats.carry_over()
        stats.restore_cost_session("s2")
        stats.apply_cost_cumulative(7.00)
        assert stats.cost_usd == 0.0

    def test_restore_into_a_new_object_bills_the_spend_since_the_last_reading(self, caplog):
        old = AcpPromptStats()
        old.begin_cost_session("s1")
        old.apply_cost_cumulative(5.00)
        new = AcpPromptStats()
        new.restore_cost_session("s1")
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.types"):
            new.apply_cost_cumulative(5.03)
        assert math.isclose(new.cost_usd, 0.03)
        assert "cost baseline unknown" not in caplog.text

    def test_a_session_with_no_dollar_reading_is_never_recorded(self, caplog):
        from kiro_crew.acp import cost_last_seen

        AcpPromptStats().begin_cost_session("s1")
        assert len(cost_last_seen._last_cumulative) == 0
        new = AcpPromptStats()
        new.restore_cost_session("s1")
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.types"):
            new.apply_cost_cumulative(0.02)
        assert new.cost_usd == 0.0
        assert "restored session s1" in caplog.text

    def test_restore_of_an_unseen_session_still_bills_nothing_and_warns(self, caplog):
        old = AcpPromptStats()
        old.begin_cost_session("s1")
        old.apply_cost_cumulative(5.00)
        new = AcpPromptStats()
        new.restore_cost_session("s2")
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.types"):
            new.apply_cost_cumulative(7.00)
        assert new.cost_usd == 0.0
        assert "restored session s2" in caplog.text

    def test_seeded_restore_never_rebills_a_lower_ledger(self):
        old = AcpPromptStats()
        old.begin_cost_session("s1")
        old.apply_cost_cumulative(5.00)
        new = AcpPromptStats()
        new.restore_cost_session("s1")
        new.apply_cost_cumulative(2.00)
        assert new.cost_usd == 0.0
        new.apply_cost_cumulative(2.05)
        assert math.isclose(new.cost_usd, 0.05)

    def test_the_second_restore_starts_from_the_readings_in_between(self):
        first = AcpPromptStats()
        first.begin_cost_session("s1")
        first.apply_cost_cumulative(1.00)
        second = AcpPromptStats()
        second.restore_cost_session("s1")
        second.apply_cost_cumulative(1.50)
        third = AcpPromptStats()
        third.restore_cost_session("s1")
        third.apply_cost_cumulative(1.75)
        assert math.isclose(third.cost_usd, 0.25)

    def test_the_map_is_bounded_and_drops_the_least_recently_seen(self, monkeypatch):
        from kiro_crew.acp import cost_last_seen

        monkeypatch.setattr(cost_last_seen, "MAX_TRACKED_SESSIONS", 2)
        cost_last_seen.note_cost_reading("a", 1.0)
        cost_last_seen.note_cost_reading("b", 2.0)
        cost_last_seen.note_cost_reading("a", 1.5)
        cost_last_seen.note_cost_reading("c", 3.0)
        assert cost_last_seen.last_seen_cost("b") is None
        assert cost_last_seen.last_seen_cost("a") == 1.5
        assert cost_last_seen.last_seen_cost("c") == 3.0
        assert cost_last_seen.evicted_count() == 1

    def test_the_unknown_baseline_warning_reports_how_many_measured_sessions_were_dropped(
        self, monkeypatch, caplog
    ):
        from kiro_crew.acp import cost_last_seen

        monkeypatch.setattr(cost_last_seen, "MAX_TRACKED_SESSIONS", 1)
        cost_last_seen.note_cost_reading("a", 1.0)
        cost_last_seen.note_cost_reading("b", 2.0)
        new = AcpPromptStats()
        new.restore_cost_session("a")
        with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.types"):
            new.apply_cost_cumulative(1.5)
        assert new.cost_usd == 0.0
        assert "1 measured sessions dropped at the cache cap" in caplog.text

    def test_importing_acp_types_does_not_need_the_scheduler(self):
        """``scripts/capture_kas_workflow.py`` imports ``acp.types`` on a host without croniter."""
        code = (
            "import sys\n"
            "class Block:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] == 'croniter':\n"
            "            raise ModuleNotFoundError(name)\n"
            "sys.meta_path.insert(0, Block())\n"
            "import kiro_crew.acp.types\n"
            "print('ok')\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )
        assert done.stdout.strip() == "ok", done.stderr[-400:]

    @pytest.mark.parametrize("kind", ["list", "dict", "int", "oversized"])
    def test_an_unusable_adapter_session_id_is_ignored_not_retained(self, kind):
        from kiro_crew.acp import cost_last_seen
        from kiro_crew.validation import MAX_ACP_SESSION_ID_LEN

        bad = {
            "list": ["s1"],
            "dict": {"id": "s1"},
            "int": 7,
            "oversized": "x" * (MAX_ACP_SESSION_ID_LEN + 1),
        }[kind]
        stats = AcpPromptStats()
        stats.begin_cost_session(bad)
        stats.apply_cost_cumulative(1.00)
        AcpPromptStats().restore_cost_session(bad)
        assert len(cost_last_seen._last_cumulative) == 0

    def test_unknown_survives_the_turn_boundary(self):
        stats = AcpPromptStats()
        stats.restore_cost_session("s1")
        stats = stats.carry_over()
        stats.apply_cost_cumulative(5.00)
        assert stats.cost_usd == 0.0

    def test_a_repeated_restore_before_any_reading_stays_unknown(self):
        stats = AcpPromptStats()
        stats.restore_cost_session("s1")
        stats.restore_cost_session("s1")
        stats.apply_cost_cumulative(5.00)
        assert stats.cost_usd == 0.0


# ── AcpClient: the real restart and restore sequence ─────────────────────


class TestClientRestartSequence:
    @pytest.fixture(autouse=True)
    def _isolate_home(self, tmp_path, _floor_monkeypatch):
        _floor_monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    def _client(self, tmp_path) -> AcpClient:
        client = AcpClient(work_dir=tmp_path)
        self._attach_process(client)
        return client

    @staticmethod
    def _attach_process(client: AcpClient) -> None:
        proc = MagicMock()
        proc.returncode = None
        proc.stdin = MagicMock()
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock()
        client._process = proc
        client._next_req_id = MagicMock(side_effect=range(1, 100))
        client._drain_notifications = AsyncMock()

    @staticmethod
    def _answer(client: AcpClient, second: dict) -> None:
        responses = {
            1: {"protocolVersion": "2025-08-22", "agentCapabilities": {"loadSession": True}},
            2: second,
        }

        async def fake_wait(req_id, timeout=50.0, *, method="", expected_mcp=None):
            return responses.get(req_id, {})

        client._wait_for_response = AsyncMock(side_effect=fake_wait)

    @staticmethod
    def _transcript(sid: str) -> None:
        session_dir = Path.home() / ".kiro" / "sessions" / "cli"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / f"{sid}.json").write_text("{}")

    @staticmethod
    def _cost(client: AcpClient, amount: float) -> None:
        client._track_usage_update(
            MagicMock(
                params={
                    "update": {
                        "sessionUpdate": "usage_update",
                        "used": 10,
                        "size": 100,
                        "cost": {"amount": amount, "currency": "USD"},
                    }
                }
            )
        )

    async def _restart_process(self, client: AcpClient) -> None:
        with patch("kiro_crew.session._untrack_pid"):
            client._reset_state()
        self._attach_process(client)

    @pytest.mark.asyncio
    async def test_adapter_restart_then_resume_bills_only_the_new_turn(self, tmp_path):
        client = self._client(tmp_path)
        self._answer(client, {"sessionId": "s1"})
        await client._initialize_session()
        self._cost(client, 5.00)
        client.last_prompt_stats = client.last_prompt_stats.carry_over()

        await self._restart_process(client)
        self._transcript("s1")
        client._resume_session_id = "s1"
        self._answer(client, {"modes": ["chat"]})
        await client._initialize_session()
        assert client._resumed is True

        # The restored ledger reports lifetime spend plus this turn's.
        self._cost(client, 5.03)
        assert client.last_prompt_stats.cost_usd == pytest.approx(0.03)

    @pytest.mark.asyncio
    async def test_fresh_client_resume_never_bills_the_lifetime(self, tmp_path):
        client = self._client(tmp_path)
        self._transcript("s1")
        client._resume_session_id = "s1"
        self._answer(client, {"modes": ["chat"]})
        await client._initialize_session()
        assert client._resumed is True

        self._cost(client, 5.00)
        assert client.last_prompt_stats.cost_usd == 0.0
        client.last_prompt_stats = client.last_prompt_stats.carry_over()
        self._cost(client, 5.04)
        assert client.last_prompt_stats.cost_usd == pytest.approx(0.04)

    @pytest.mark.asyncio
    async def test_restart_onto_a_new_session_bills_from_zero(self, tmp_path):
        client = self._client(tmp_path)
        self._answer(client, {"sessionId": "s1"})
        await client._initialize_session()
        self._cost(client, 5.00)
        client.last_prompt_stats = client.last_prompt_stats.carry_over()

        await self._restart_process(client)
        self._answer(client, {"sessionId": "s2"})
        await client._initialize_session()
        assert client._resumed is False

        self._cost(client, 0.02)
        assert client.last_prompt_stats.cost_usd == pytest.approx(0.02)

    @pytest.mark.asyncio
    async def test_a_second_client_resuming_a_session_bills_only_the_new_turn(self, tmp_path):
        first = self._client(tmp_path)
        self._answer(first, {"sessionId": "s1"})
        await first._initialize_session()
        self._cost(first, 5.00)

        second = self._client(tmp_path)
        self._transcript("s1")
        second._resume_session_id = "s1"
        self._answer(second, {"modes": ["chat"]})
        await second._initialize_session()
        assert second._resumed is True

        self._cost(second, 5.03)
        assert second.last_prompt_stats.cost_usd == pytest.approx(0.03)
