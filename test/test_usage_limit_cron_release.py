"""A scheduled job's saved usage-limit hold ends when the account can run again.

Spec: ``docs/system-specs/common/error-handling.md``, "Usage limit mid-turn", rule 3. Each
test holds a real job in a real cron store with a Kiro 402, then publishes a usage reading
the way the dashboard does, and reads the store back.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from usage_limit_fakes import kas_402_error

from kiro_crew import usage_limit_pause
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.cron import CronJob, CronService
from kiro_crew.dashboard import usage_limit_refresh
from kiro_crew.dashboard.handlers import sessions
from kiro_crew.usage_limit_cron_hold import hold_for_usage_limit

_DAY = 86400.0


@pytest.fixture(autouse=True)
def _fresh_usage_cache(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "_usage_cache",
        "_usage_cache_ts",
        "_usage_cache_vault_fp",
        "_usage_cache_user_id",
        "_vault_signin_marker",
    ):
        _floor_monkeypatch.setattr(sessions, name, getattr(sessions, name))


def _publish(user: str | None, *, weekly: float) -> None:
    """One reading for *user* (``None``: the answer named no user), through the dashboard's publish."""
    now = time.time()
    windows = [
        {"name": "5-hour limit", "percent": 10.0, "resets_at": now + 3600},
        {"name": "Weekly limit", "percent": weekly, "resets_at": now + 6 * _DAY},
    ]
    payload = {"plan": "Pro", "email": f"{user}@example.com", "windows": windows}
    sessions._publish_usage(payload, user_id=user)


def _raised(error: dict[str, Any], backend: str) -> AcpError:
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(error, backend=backend)
    return excinfo.value


def _kiro_402() -> AcpError:
    return _raised(kas_402_error(), "kas")


def _other_harness_limit() -> AcpError:
    message = "You've hit your usage limit. It resets in 24 hours."
    return _raised({"code": -32000, "message": message, "data": {}}, "claude")


def _stored(base: Path, job_id: str) -> CronJob:
    svc = CronService(base_dir=base)
    svc._load()
    job = svc.get_job(job_id)
    assert job is not None
    return job


async def _held(base: Path, exc: AcpError, **fields: Any) -> tuple[CronService, Any, str]:
    """A service whose one job met *exc* and saved its hold, bound to the pause rule."""
    svc = CronService(base_dir=base)
    svc._load()
    job_id = (await svc.add_job_async(name="watcher", message="m", every_secs=300)).id
    state = SimpleNamespace(crons=svc, _background_tasks=set())
    usage_limit_refresh.bind(state)
    _publish("a", weekly=100.0)

    async def turn(run: CronJob) -> None:
        assert hold_for_usage_limit(run, exc, None) is not None
        run.last_status = "error"
        for name, value in fields.items():
            setattr(run, name, value)

    svc._on_job = turn
    job = svc.get_job(job_id)
    assert job is not None
    await svc._execute_with_timeout(job)
    await asyncio.to_thread(svc._merge_job_result, job)
    assert _stored(base, job_id).limit_hold_until > time.time()
    return svc, state, job_id


async def _settle(state: Any) -> None:
    await asyncio.gather(*list(state._background_tasks))


@pytest.mark.asyncio
async def test_another_account_ends_the_saved_hold(tmp_path: Path) -> None:
    svc, state, job_id = await _held(tmp_path, _kiro_402())
    # Spent too, so only the change of account can end the hold.
    _publish("b", weekly=100.0)
    await _settle(state)
    stored = _stored(tmp_path, job_id)
    assert (stored.limit_hold_until, stored.limit_hold_from_usage) == (0.0, False)
    live = svc.get_job(job_id)
    assert live is not None and live.failure_backoff_until() is None


@pytest.mark.asyncio
async def test_a_reading_with_no_spent_window_ends_the_saved_hold(tmp_path: Path) -> None:
    _svc, state, job_id = await _held(tmp_path, _kiro_402())
    _publish("a", weekly=40.0)
    await _settle(state)
    assert _stored(tmp_path, job_id).limit_hold_until == 0.0


@pytest.mark.asyncio
async def test_the_hold_stays_while_a_window_is_spent(tmp_path: Path) -> None:
    _svc, state, job_id = await _held(tmp_path, _kiro_402())
    before = _stored(tmp_path, job_id).limit_hold_until
    _publish("a", weekly=100.0)
    # A reading with no windows says nothing about them.
    usage_limit_pause.note_usage_windows([])
    await _settle(state)
    stored = _stored(tmp_path, job_id)
    assert (stored.limit_hold_until, stored.limit_hold_from_usage) == (before, True)


@pytest.mark.asyncio
async def test_a_reading_that_names_no_account_is_no_change_of_account(tmp_path: Path) -> None:
    _svc, state, job_id = await _held(tmp_path, _kiro_402())
    before = _stored(tmp_path, job_id).limit_hold_until
    _publish(None, weekly=100.0)
    _publish("a", weekly=100.0)
    await _settle(state)
    assert _stored(tmp_path, job_id).limit_hold_until == before
    # A move to another account is still seen across a reading that named none.
    _publish(None, weekly=100.0)
    _publish("b", weekly=100.0)
    await _settle(state)
    assert _stored(tmp_path, job_id).limit_hold_until == 0.0


@pytest.mark.asyncio
async def test_a_limit_that_named_its_own_reset_keeps_its_hold(tmp_path: Path) -> None:
    """Another harness's limit: the Kiro account's change and its reading do not concern it."""
    _svc, state, job_id = await _held(tmp_path, _other_harness_limit())
    before = _stored(tmp_path, job_id).limit_hold_until
    _publish("b", weekly=5.0)
    await _settle(state)
    assert _stored(tmp_path, job_id).limit_hold_until == before


@pytest.mark.asyncio
async def test_a_failure_streak_keeps_its_backoff(tmp_path: Path) -> None:
    _svc, state, job_id = await _held(
        tmp_path, _kiro_402(), consecutive_failures=6, auto_pause_after_failures=0
    )
    _publish("b", weekly=5.0)
    await _settle(state)
    stored = _stored(tmp_path, job_id)
    assert stored.limit_hold_until == 0.0 and stored.consecutive_failures == 6


@pytest.mark.asyncio
async def test_a_failed_save_keeps_the_hold_and_the_next_reading_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, state, job_id = await _held(tmp_path, _kiro_402())
    before = _stored(tmp_path, job_id).limit_hold_until

    def refuse() -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(svc, "_save", refuse)
        _publish("a", weekly=40.0)
        await _settle(state)
    live = svc.get_job(job_id)
    assert live is not None and live.limit_hold_until == before
    _publish("a", weekly=40.0)
    await _settle(state)
    assert _stored(tmp_path, job_id).limit_hold_until == 0.0
