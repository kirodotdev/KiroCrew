"""What the usage pause reads and reports: the usage routes' ``usage_pause``, and the reads it keeps.

Spec: ``docs/system-specs/common/error-handling.md``, "Usage pause at a chosen percent".
``GET /api/sessions/usage`` and ``POST /api/sessions/usage/refresh`` carry the rule's
status beside the reading they serve, judged on that reading, so the account view shows
armed or paused; Enable now is a config write followed by that refresh. While the rule is
armed, the gateway reads usage on the poll's own interval with no page open
(``usage_limit_refresh.read_while_armed``).
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from _hot_reload_helpers import prime_live
from session_usage_helpers import _reset_usage_globals

import kiro_crew.dashboard.handlers.sessions as sessions_mod
from kiro_crew import usage_limit_pause
from kiro_crew.dashboard import usage_limit_refresh

pytestmark = pytest.mark.usefixtures("no_ambient_kiro_api_key")

#: Resets far ahead of any clock this suite runs under, and a cache stamp past them, so
#: the GET serves the cache and starts no refresh without a wall-clock read.
FIVE_HOUR_RESET = 4_102_444_800.0
WEEKLY_RESET = FIVE_HOUR_RESET + 5 * 86400.0
FRESH = FIVE_HOUR_RESET + 86400.0


@pytest.fixture(autouse=True)
def _reset():
    _reset_usage_globals()
    usage_limit_pause.reset_state()
    yield
    _reset_usage_globals()
    usage_limit_pause.reset_state()


def _publish(five_hour: float) -> None:
    sessions_mod._publish_usage(
        {
            "plan": "KIRO PRO",
            "windows": [
                {"name": "5-hour limit", "percent": five_hour, "resets_at": FIVE_HOUR_RESET},
                {"name": "Weekly limit", "percent": 40.0, "resets_at": WEEKLY_RESET},
            ],
        }
    )


def _request() -> MagicMock:
    request = MagicMock()
    request.app = {"state": SimpleNamespace(_background_tasks=set())}
    return request


async def _get() -> dict[str, Any]:
    with (
        patch.object(sessions_mod, "reject_if_kiro_unverified", AsyncMock(return_value=None)),
        patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=False)),
        patch.object(sessions_mod, "_whoami_skip_allowed", lambda: False),
        patch.object(sessions_mod, "_note_account", AsyncMock(return_value=False)),
        patch.object(sessions_mod, "_fetch_usage_bg", AsyncMock()) as fetch,
    ):
        resp = await sessions_mod.api_sessions_usage(_request())
    fetch.assert_not_called()
    assert resp.status == 200
    return json.loads(resp.text)


class TestTheRoutesReportTheRule:
    @pytest.mark.asyncio
    async def test_the_get_names_the_pause_beside_the_reading_it_serves(self) -> None:
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        _publish(92.0)
        sessions_mod._usage_cache_ts = FRESH
        body = await _get()
        assert [w["percent"] for w in body["usage"]["windows"]] == [92.0, 40.0]
        assert body["usage_pause"] == {
            "enabled": True,
            "percent": 85,
            "paused_until": FIVE_HOUR_RESET,
            "window": "5-hour limit",
        }

    @pytest.mark.asyncio
    async def test_below_the_share_the_get_says_armed(self) -> None:
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        _publish(84.0)
        sessions_mod._usage_cache_ts = FRESH
        assert (await _get())["usage_pause"] == {"enabled": True, "percent": 85}

    @pytest.mark.asyncio
    async def test_enable_now_is_judged_on_the_reading_its_refresh_publishes(self) -> None:
        # The rule was just armed while the held reading was below the share; the
        # refresh Enable now asks for publishes a reading past it.
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        _publish(60.0)

        async def refresh(state: Any, *, vault_owned: bool) -> None:
            _publish(91.0)

        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "_fetch_usage_then_alert", refresh),
        ):
            resp = await sessions_mod.api_sessions_usage_refresh(_request())
        body = json.loads(resp.text)
        assert resp.status == 200
        assert body["usage_pause"]["paused_until"] == FIVE_HOUR_RESET
        assert usage_limit_pause.hold_until(FIVE_HOUR_RESET - 60) == FIVE_HOUR_RESET


class TestReadsWhileArmed:
    def test_a_read_is_due_only_while_armed_and_past_the_interval(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = 1_900_000_000.0
        monkeypatch.setattr(sessions_mod, "_usage_cache_ts", now - sessions_mod._USAGE_REFRESH_SECS)
        assert usage_limit_refresh._armed_read_due(now) is False  # the rule is off
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        assert usage_limit_refresh._armed_read_due(now) is True
        monkeypatch.setattr(sessions_mod, "_usage_fetching", True)
        assert usage_limit_refresh._armed_read_due(now) is True  # the reader joins it
        monkeypatch.setattr(sessions_mod, "_usage_fetching", False)
        monkeypatch.setattr(sessions_mod, "_usage_cache_ts", now - 1)
        assert usage_limit_refresh._armed_read_due(now) is False  # an open page keeps it fresh

    @pytest.mark.asyncio
    async def test_the_loop_reads_when_due_and_keeps_going_after_a_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        due = iter([True, False, True])
        reads: list[object] = []
        order: list[str] = []
        checks = 0

        async def pause(_secs: float) -> None:
            nonlocal checks
            order.append("pause")
            checks += 1
            if checks > 3:
                raise asyncio.CancelledError

        async def read(state: object, **_kwargs: object) -> None:
            order.append("read")
            reads.append(state)
            if len(reads) == 1:
                raise RuntimeError("usage service down")

        monkeypatch.setattr(usage_limit_refresh, "_pause", pause)
        monkeypatch.setattr(usage_limit_refresh, "_armed_read_due", lambda _now: next(due))
        monkeypatch.setattr(usage_limit_refresh, "_read", read)
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        usage_limit_pause.begin_initial_read()
        state = object()
        with pytest.raises(asyncio.CancelledError):
            await usage_limit_refresh.read_while_armed(state)
        assert reads == [state, state]
        assert order[0] == "read"
        assert usage_limit_pause.threshold_hold_until() is None

    @pytest.mark.asyncio
    async def test_the_timer_alerts_and_skips_when_another_refresh_finished(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = {"available": True}
        replacement = {"available": True, "windows": []}
        monkeypatch.setattr(sessions_mod, "_usage_cache", cache)
        monkeypatch.setattr(sessions_mod, "_usage_fetching", False)
        vault = AsyncMock(return_value=True)
        alerting = AsyncMock(return_value=None)
        direct = AsyncMock(return_value=None)
        monkeypatch.setattr(sessions_mod, "_vault_owns_usage", vault)
        monkeypatch.setattr(sessions_mod, "_fetch_usage_then_alert", alerting)
        monkeypatch.setattr(sessions_mod, "_fetch_usage_bg", direct)
        state = SimpleNamespace()

        await usage_limit_refresh._read(state, only_if_cache_is=cache)
        alerting.assert_awaited_once_with(state, vault_owned=True)
        direct.assert_not_awaited()

        sessions_mod._usage_cache = replacement
        await usage_limit_refresh._read(state, only_if_cache_is=cache)
        assert alerting.await_count == 1
        direct.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_it_starts_once_per_dashboard(self, monkeypatch: pytest.MonkeyPatch) -> None:
        started = asyncio.Event()

        async def loop(_state: object) -> None:
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(usage_limit_refresh, "read_while_armed", loop)
        prime_live("agent", usage_pause_enabled=True, usage_pause_percent=85)
        state = SimpleNamespace()
        before = time.time()
        usage_limit_refresh.start_reads_while_armed(state)
        held_until = usage_limit_pause.threshold_hold_until(before)
        assert held_until is not None
        assert held_until - before == pytest.approx(usage_limit_pause.INITIAL_READ_MAX_SECS, abs=1)
        task = state._usage_pause_reads
        usage_limit_refresh.start_reads_while_armed(state)
        assert state._usage_pause_reads is task
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
