"""A scheduled job's hold ends when the account can run again before the reset.

Spec: ``docs/system-specs/common/error-handling.md``, "Usage limit mid-turn", rule 3. Each
test holds a real job in a real cron store with a Kiro 402, publishes a usage reading the
way the dashboard does, and asks the job, as the scheduler does, how long it waits.
"""

from __future__ import annotations

import asyncio
import copy
import time
from pathlib import Path
from typing import Any

import pytest
from usage_limit_fakes import kas_402_error

from kiro_crew import usage_limit_pause
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.cron import CronJob, CronService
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


def _publish(
    user: str | None, *, weekly: float, five_hour: float = 10.0, email: str | None = None
) -> None:
    """One reading through the dashboard's publish: *user* is the user id, *email* the e-mail.

    With neither, the answer named nobody.
    """
    now = time.time()
    windows = [
        {"name": "5-hour limit", "percent": five_hour, "resets_at": now + 3600},
        {"name": "Weekly limit", "percent": weekly, "resets_at": now + 6 * _DAY},
    ]
    payload: dict[str, Any] = {"plan": "Pro", "windows": windows}
    if email:
        payload["email"] = email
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


def _stored(base: Path) -> CronJob:
    svc = CronService(base_dir=base)
    svc._load()
    (job,) = svc.list_jobs(include_disabled=True)
    return job


def _waits(base: Path) -> float | None:
    """The stored job's wait in days, as every schedule reader asks for it."""
    until = _stored(base).failure_backoff_until()
    return None if until is None else round((until - time.time()) / _DAY, 1)


async def _run(svc: CronService, *limits: AcpError) -> CronJob:
    """Run the one job of *svc* once for each of *limits*, each run meeting that limit."""
    (job,) = svc.list_jobs(include_disabled=True)
    for exc in limits:

        async def turn(run: CronJob, exc: AcpError = exc) -> None:
            assert hold_for_usage_limit(run, exc, None) is not None
            run.last_status = "error"

        svc._on_job = turn
        await svc._execute_with_timeout(job)
        await asyncio.to_thread(svc._merge_job_result, job)
        (job,) = svc.list_jobs(include_disabled=True)
    return job


async def _held(
    base: Path, *limits: AcpError, user: str | None = "a", email: str | None = None
) -> CronService:
    """A service whose one job met *limits* while account *user* had its weekly window spent."""
    svc = CronService(base_dir=base)
    svc._load()
    await svc.add_job_async(name="watcher", message="m", every_secs=300)
    _publish(user, weekly=100.0, email=email)
    await _run(svc, *limits)
    assert _waits(base) is not None
    return svc


@pytest.mark.asyncio
async def test_another_account_ends_the_hold(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    # Spent too, so only the change of account can end the hold.
    _publish("b", weekly=100.0)
    assert _waits(tmp_path) is None
    # Back on the spent account, the job would only meet the limit again.
    _publish("a", weekly=100.0)
    assert _waits(tmp_path) == 6.0


@pytest.mark.asyncio
async def test_leaving_the_account_ends_the_hold_before_the_next_reading(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    usage_limit_pause.forget_account()
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_reading_with_no_spent_window_ends_the_hold(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    _publish("a", weekly=40.0)
    assert _waits(tmp_path) is None
    # A failed refresh carries no windows and takes nothing back.
    sessions._publish_usage({"available": False})
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_the_hold_stays_while_a_window_is_spent(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    _publish("a", weekly=100.0)
    sessions._publish_usage({"available": False})
    assert _waits(tmp_path) == 6.0


@pytest.mark.asyncio
async def test_a_reading_that_names_no_account_is_no_change_of_account(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    _publish(None, weekly=100.0)
    assert _waits(tmp_path) == 6.0
    _publish("a", weekly=100.0)
    assert _waits(tmp_path) == 6.0
    # A move to another account is still seen across a reading that named none.
    _publish(None, weekly=100.0)
    _publish("b", weekly=100.0)
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_hold_that_names_no_account_ends_only_without_a_spent_window(
    tmp_path: Path,
) -> None:
    await _held(tmp_path, _kiro_402(), user=None)
    assert _stored(tmp_path).usage_hold_account == ""
    _publish("b", weekly=100.0)
    assert _waits(tmp_path) == 6.0
    _publish("b", weekly=5.0)
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_hold_from_an_unnamed_reading_is_not_the_previous_accounts(tmp_path: Path) -> None:
    _publish("a", weekly=5.0)
    await _held(tmp_path, _kiro_402(), user=None)
    assert _stored(tmp_path).usage_hold_account == ""
    # The reading that set the hold was b's: naming b now is no change of account.
    _publish("b", weekly=100.0)
    assert _waits(tmp_path) == 6.0
    _publish("b", weekly=5.0)
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_store_that_cannot_be_written_does_not_keep_the_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = await _held(tmp_path, _kiro_402())

    def refuse() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(svc, "_save", refuse)
    _publish("b", weekly=100.0)
    (live,) = svc.list_jobs()
    assert live.failure_backoff_until() is None and _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_run_saved_after_the_change_does_not_bring_the_hold_back(tmp_path: Path) -> None:
    svc = await _held(tmp_path, _kiro_402())
    (live,) = svc.list_jobs()
    finishing = copy.deepcopy(live)
    _publish("b", weekly=100.0)
    await asyncio.to_thread(svc._merge_job_result, finishing)
    assert _stored(tmp_path).usage_hold_until > time.time(), "the late save wrote it"
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_reset_another_harness_named_outlives_the_kiro_hold(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402(), _other_harness_limit())
    assert _waits(tmp_path) == 6.0, "the later of the two"
    _publish("b", weekly=5.0)
    assert _waits(tmp_path) == 1.0


@pytest.mark.asyncio
async def test_the_new_accounts_own_limit_holds_the_job(tmp_path: Path) -> None:
    svc = await _held(tmp_path, _kiro_402())
    _publish("b", weekly=100.0)
    await _run(svc, _kiro_402())
    assert _waits(tmp_path) == 6.0
    _publish("a", weekly=100.0)
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_after_a_restart_the_hold_stands_until_a_reading_disproves_it(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    usage_limit_pause.reset_state()  # what a new process starts from
    assert _waits(tmp_path) == 6.0
    _publish("a", weekly=100.0)
    assert _waits(tmp_path) == 6.0
    _publish("b", weekly=100.0)
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_success_clears_both_resets_and_the_store_names_no_account(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402(), _other_harness_limit())
    job = _stored(tmp_path)
    assert job.usage_hold_account and "a@example.com" not in job.usage_hold_account
    job.record_success()
    assert (job.limit_hold_until, job.usage_hold_until, job.usage_hold_account) == (0.0, 0.0, "")


def _publish_key(key: str) -> None:
    """The dashboard's no-limit answer for an API key: it names the key and has no windows."""
    from kiro_crew.agent_sdk.engine_sign_in import api_key_identity

    payload = {"available": False, "reason": "plan_without_limit"}
    sessions._publish_usage(payload, vault_fp=api_key_identity(key))


@pytest.mark.asyncio
async def test_a_change_from_one_api_key_to_another_ends_the_hold(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    job = _stored(tmp_path)
    _publish_key("one")
    job.usage_hold_account = usage_limit_pause.hold_account()
    assert job.failure_backoff_until() is not None
    _publish_key("two")
    assert job.failure_backoff_until() is None


@pytest.mark.asyncio
async def test_a_spent_short_window_does_not_revive_the_weekly_hold(tmp_path: Path) -> None:
    await _held(tmp_path, _kiro_402())
    _publish("a", weekly=5.0)
    assert _waits(tmp_path) is None
    _publish("a", weekly=5.0, five_hour=100.0)
    until = _stored(tmp_path).failure_backoff_until()
    assert until is not None and until - time.time() == pytest.approx(3600, abs=60)


@pytest.mark.asyncio
async def test_a_builder_id_is_known_by_its_email(tmp_path: Path) -> None:
    """Its kiro-cli token carries no user id, so the e-mail is what names the account."""
    _publish(None, weekly=100.0, email="a@example.com")
    await _held(tmp_path, _kiro_402(), user=None, email="a@example.com")
    _publish(None, weekly=100.0, email="a@example.com")
    assert _waits(tmp_path) == 6.0
    # The new account has credits and no windows, so only its name can end the hold.
    sessions._publish_usage({"credits_plan": 1000, "email": "b@example.com"})
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_reading_that_lacks_the_user_id_is_the_same_account_by_email(
    tmp_path: Path,
) -> None:
    await _held(tmp_path, _kiro_402(), email="a@example.com")
    _publish(None, weekly=100.0, email="a@example.com")
    assert _waits(tmp_path) == 6.0
    # What the reading lacked is not forgotten: another user id is another account.
    _publish("b", weekly=100.0)
    assert _waits(tmp_path) is None


@pytest.mark.asyncio
async def test_a_new_hold_keeps_the_email_an_earlier_reading_named(tmp_path: Path) -> None:
    _publish("a", weekly=100.0, email="a@example.com")
    await _held(tmp_path, _kiro_402())  # its own reading names the user id only
    # A Builder ID with credits and no windows: only the e-mail tells the two apart.
    sessions._publish_usage({"credits_plan": 1000, "email": "b@example.com"})
    assert _waits(tmp_path) is None


@pytest.mark.parametrize("user", ["a", None], ids=["user-id", "builder-id"])
def test_a_reading_without_the_email_keeps_the_background_hold(user: str | None) -> None:
    _publish(user, weekly=100.0, email="a@example.com")
    reset_at = time.time() + _DAY
    usage_limit_pause.note_hold(reset_at)
    _publish(user, weekly=100.0)
    assert usage_limit_pause.hold_until() == reset_at
    _publish(user, weekly=100.0, email="a@example.com")
    assert usage_limit_pause.hold_until() == reset_at
    _publish(user, weekly=100.0, email="b@example.com")
    assert usage_limit_pause.hold_until() is None
