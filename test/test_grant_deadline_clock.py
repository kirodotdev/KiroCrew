"""Auto-approve grants and AWS hand-out approvals end after their length of real time.

A host suspend stops ``time.monotonic()`` on Linux and macOS, so these deadlines are kept
on a clock that keeps counting through one. The host here is modelled: its awake time
stands still while the clock that counts a suspend moves on. Windows is left out because
``time.monotonic()`` already counts a sleep there.
"""

from __future__ import annotations

import sys
import time
import types
from collections.abc import Callable
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from aws_vend_fakes import (  # noqa: F401 - fixtures
    Owner,
    access_event,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from test_chat_yolo import SESSION, _new_process, home  # noqa: F401 - home is a fixture

from kiro_crew import aws_consent, kept_grants, kept_yolo, platform_compat, platform_compat_runtime
from kiro_crew import safety_override as so
from kiro_crew import safety_override_grant, task_executor
from kiro_crew.apps import aws_cli_sdk
from kiro_crew.aws_vend import hold, state
from kiro_crew.connections import crew_oauth_proxy
from kiro_crew.dashboard import chat_yolo

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="time.monotonic() already counts a sleep on Windows"
)

#: The modelled host's clock that keeps counting through a suspend: an id no platform has,
#: selected as the deadline clock, so the model holds whatever clocks the real host has.
_COUNTS_SLEEP = 999_999


#: A 30-minute grant and a 10-minute task grant, passed by position: these are lengths on the
#: modelled clock, not waits on the real one.
_GRANT_SECS = 1800
_TASK_GRANT_SECS = 600
#: A suspend shorter than every grant here, so each grant is still on after it.
_SUSPEND_SECS = 900.0
#: The modelled host's wall clock while it has been neither awake nor asleep: a made-up epoch.
_WALL_AT_BOOT = 1_700_000_000.0


class _SleepyHost:
    """A ``time`` module for a host that can sleep: ``asleep`` reaches only ``_COUNTS_SLEEP``.

    The host's wall clock (:meth:`wall`) counts ``asleep`` too. It reaches only a module a
    test hands :meth:`time_reading` or :meth:`datetime_reading` to.
    """

    def __init__(self) -> None:
        self.awake = 1000.0
        self.asleep = 0.0
        self.module = types.ModuleType("time")
        vars(self.module).update({k: v for k, v in vars(time).items() if not k.startswith("__")})
        self.module.monotonic = lambda: self.awake
        self.module.clock_gettime = self._clock_gettime

    def _clock_gettime(self, clock_id: int) -> float:
        return self.awake + (self.asleep if clock_id == _COUNTS_SLEEP else 0.0)

    def wall(self) -> float:
        """``time.time()`` on this host."""
        return _WALL_AT_BOOT + self.awake + self.asleep

    def sleeps_in_wall_read(self) -> float:
        """A wall-clock read a suspend lands in: it answers the time after the suspend."""
        self.asleep = _SUSPEND_SECS
        return self.wall()

    def sleeps_after_wall_read(self) -> float:
        """A wall-clock read a suspend lands right after: it answers the time before it."""
        now = self.wall()
        self.asleep = _SUSPEND_SECS
        return now

    def time_reading(self, wall: Callable[[], float]) -> types.ModuleType:
        """The ``time`` module, with *wall* as its ``time.time()``."""
        module = types.ModuleType("time")
        vars(module).update({k: v for k, v in vars(time).items() if not k.startswith("__")})
        module.time = wall
        return module

    def datetime_reading(self, wall: Callable[[], float]) -> type[datetime]:
        """``datetime``, with *wall* as the clock ``datetime.now()`` reads."""

        class _HostDatetime(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                return datetime.fromtimestamp(wall(), tz)

        return _HostDatetime


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _SleepyHost:
    sleepy = _SleepyHost()
    # Through the facade, which reaches every module of its family that holds ``time``.
    monkeypatch.setattr(platform_compat, "time", sleepy.module)
    monkeypatch.setattr(platform_compat_runtime, "_DEADLINE_CLOCK_ID", _COUNTS_SLEEP)
    # raising=False: the grant module may hold no ``time`` of its own to replace.
    monkeypatch.setattr(safety_override_grant, "time", sleepy.module, raising=False)
    monkeypatch.setattr(so, "sel", MagicMock())
    return sleepy


def test_a_timed_grant_ends_when_the_host_sleeps_past_it(host: _SleepyHost) -> None:
    grant = so.SafetyOverride()
    assert grant.activate("dashboard", _GRANT_SECS).active
    host.asleep = 7200.0
    assert grant.is_active() is False
    assert grant.remaining_secs() == 0
    assert grant.status().active is False


def test_a_task_scoped_grant_ends_when_the_host_sleeps_past_it(host: _SleepyHost) -> None:
    grant = so.SafetyOverride()
    assert grant.activate_scoped("taskrunner:t1:autoapprove", "dashboard", _TASK_GRANT_SECS).active
    host.asleep = 7200.0
    assert grant.scope_remaining_secs("taskrunner:t1:autoapprove") == 0
    assert grant.is_scope_active("taskrunner:t1:autoapprove") is False


def test_a_task_grant_the_host_slept_past_is_not_renewed(host: _SleepyHost) -> None:
    """A renewal right after a sleep past the grant's end does not slide it forward.

    900 s: past the 10-minute grant and inside the 30-minute cap the LTS edition sets.
    """
    grant = so.SafetyOverride()
    assert grant.activate_scoped("taskrunner:t1:autoapprove", "dashboard", _TASK_GRANT_SECS).active
    host.asleep = 900.0
    assert grant.renew_scoped("taskrunner:t1:autoapprove", "dashboard").renewed is False
    assert grant.scope_remaining_secs("taskrunner:t1:autoapprove") == 0


@pytest.mark.asyncio
async def test_a_run_is_not_approved_when_the_host_sleeps_between_check_and_renewal(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's grant was live when checked, then the host slept past its end."""
    grant = so.SafetyOverride()
    scope = "taskrunner:t1:autoapprove"
    assert grant.activate_scoped(scope, "dashboard", _TASK_GRANT_SECS).active
    renew = grant.renew_scoped

    def renew_after_a_sleep(*args, **kwargs):
        host.asleep = 900.0
        return renew(*args, **kwargs)

    monkeypatch.setattr(grant, "renew_scoped", renew_after_a_sleep)
    monkeypatch.setattr(task_executor, "safety_override", lambda: grant)
    monkeypatch.setattr(task_executor, "sel", MagicMock())
    run = types.SimpleNamespace(auto_approve=True, task_id="t1")
    trust = task_executor._RunTrust(run, types.SimpleNamespace(index=1))

    assert await trust.offer(MagicMock()) is None
    assert run.auto_approve is False
    assert grant.is_scope_active(scope) is False


class _SleepsAtTheLock:
    """A store's lock on a host that sleeps past what it holds while a caller waits for it."""

    def __init__(self, host: _SleepyHost, lock) -> None:
        self._host = host
        self._lock = lock

    def __enter__(self) -> None:
        self._host.asleep = 7200.0
        self._lock.acquire()

    def __exit__(self, *exc_info: object) -> None:
        self._lock.release()


def test_a_grant_is_judged_on_the_clock_read_after_its_lock_is_taken(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = so.SafetyOverride()
    scope = "taskrunner:t1:autoapprove"
    assert grant.activate("dashboard", _GRANT_SECS).active
    assert grant.activate_scoped(scope, "dashboard", _TASK_GRANT_SECS).active
    monkeypatch.setattr(grant, "_lock", _SleepsAtTheLock(host, grant._lock))

    host.asleep = 0.0
    assert grant.renew_scoped(scope, "dashboard").renewed is False
    host.asleep = 0.0
    assert grant.is_active() is False
    host.asleep = 0.0
    assert grant.is_scope_active(scope) is False


def test_a_task_grant_counts_its_length_from_after_a_sleep_in_its_audit(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = so.SafetyOverride()
    scope = "taskrunner:t1:autoapprove"

    def audit_while_the_host_sleeps(**_kwargs: object) -> None:
        host.asleep = 900.0

    monkeypatch.setattr(grant, "_log_sel", audit_while_the_host_sleeps)
    assert grant.activate_scoped(scope, "dashboard", _TASK_GRANT_SECS).active is True
    assert grant.is_scope_active(scope) is True


def test_a_grant_lasts_its_length_when_the_host_stays_awake(host: _SleepyHost) -> None:
    grant = so.SafetyOverride()
    assert grant.activate("dashboard", _GRANT_SECS).active
    assert grant.activate_scoped("s", "dashboard", _TASK_GRANT_SECS).active
    host.awake += 590.0
    assert grant.is_active() is True
    assert grant.is_scope_active("s") is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home")
async def test_an_aws_ask_and_approval_end_when_the_host_sleeps_past_them(
    host: _SleepyHost, fake_aws
) -> None:
    owner = Owner("s1")
    approved = access_event(task="made-up task A", call_id="call-1")
    assert await hold.first_use(approved) == hold.TERM
    assert state.note_approval("s1", approved, owner)
    waiting = access_event(task="made-up task B", call_id="call-2")
    assert await hold.first_use(waiting) == hold.TERM
    assert state.ask_for("call-2") is not None

    host.asleep = state.ASK_TTL_SECS + 60.0
    assert state.take_approval("s1", state.call_arguments(approved)) is None
    assert state.ask_for("call-2") is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home")
async def test_an_aws_approval_is_judged_on_the_clock_read_after_its_lock_is_taken(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch, fake_aws
) -> None:
    approved = access_event(task="made-up task A", call_id="call-1")
    assert await hold.first_use(approved) == hold.TERM
    assert state.note_approval("s1", approved, Owner("s1"))
    monkeypatch.setattr(state, "_lock", _SleepsAtTheLock(host, state._lock))
    assert state.take_approval("s1", state.call_arguments(approved)) is None


def test_a_connection_approval_is_judged_on_the_clock_read_after_its_lock_is_taken(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval = crew_oauth_proxy._Approval(
        "s1",
        "srv",
        "tool",
        crew_oauth_proxy.args_digest({}),
        "tok",
        platform_compat.deadline_now() + crew_oauth_proxy._APPROVAL_TTL_SECS,
    )
    monkeypatch.setattr(crew_oauth_proxy, "_approvals", [approval])
    monkeypatch.setattr(crew_oauth_proxy, "_lock", _SleepsAtTheLock(host, crew_oauth_proxy._lock))
    assert crew_oauth_proxy.consume_approval("s1", "srv", "tool", {}) is False


def test_a_saved_grant_ends_no_later_than_memory_when_the_host_sleeps_in_the_save(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept record's expiry and activation, converted to the wall clock, take no extra time."""
    grant = so.SafetyOverride()
    assert grant.activate("dashboard", _GRANT_SECS).active
    monkeypatch.setattr(kept_yolo, "time", host.time_reading(host.sleeps_in_wall_read))
    body = kept_yolo._snapshot(grant)
    assert body is not None
    now, mono = host.wall(), platform_compat.deadline_now()
    assert body["expires_at"] <= now + (grant._expires_at - mono)
    assert body["activated_at"] <= now - (mono - grant._activated_at)


@pytest.mark.usefixtures("home")
def test_a_kept_arm_saves_no_later_an_expiry_than_it_installs_when_the_host_sleeps_in_it(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_yolo.restore_at_boot()  # from here on this process records its own grant
    reading = host.datetime_reading(host.sleeps_in_wall_read)
    monkeypatch.setattr(so, "datetime", reading)  # through the facade: every holder
    grant = so.safety_override()
    assert grant.activate("dashboard", _GRANT_SECS).active
    record = kept_grants.read_record(kept_grants.YOLO_RECORD, "yolo")
    assert record is not None
    assert record["expires_at"] <= host.wall() + (
        grant._expires_at - platform_compat.deadline_now()
    )


@pytest.mark.usefixtures("home")
def test_a_restored_grant_ends_by_its_saved_expiry_when_the_host_sleeps_in_the_restore(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_at = host.wall()
    body = {
        "scope": kept_yolo._GATEWAY_SCOPE,
        "source": "dashboard",
        "permanent": False,
        "expires_at": saved_at + _GRANT_SECS,
        "activated_at": saved_at,
    }
    monkeypatch.setattr(kept_yolo, "time", host.time_reading(host.sleeps_after_wall_read))
    assert kept_yolo._restore(body, 0) is not None
    grant = so.safety_override()
    assert host.wall() + (grant._expires_at - platform_compat.deadline_now()) <= body["expires_at"]
    host.awake += body["expires_at"] - host.wall()
    assert grant.is_active() is False


def _restore_a_chat_grant(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch, wall: Callable[[], float]
) -> chat_yolo.ChatGrant:
    """Arm a chat's grant, then restore it in a new process whose wall-clock read is *wall*.

    Returns the grant as the first process saved it.
    """
    monkeypatch.setattr(chat_yolo, "time", host.time_reading(host.wall))
    chat_yolo.restore_at_boot()
    chat_yolo.set_available(True)
    assert chat_yolo.arm(SESSION, "chat-1-a")
    [saved] = chat_yolo.grants()
    _new_process()
    monkeypatch.setattr(chat_yolo, "time", host.time_reading(wall))
    assert chat_yolo.restore_at_boot() == 1
    return saved


@pytest.mark.usefixtures("home")
def test_a_restored_chat_grant_ends_by_its_saved_expiry_when_the_host_sleeps_in_the_restore(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = _restore_a_chat_grant(host, monkeypatch, host.sleeps_after_wall_read)
    [kept] = chat_yolo.grants()
    assert host.wall() + (kept.expires_at - chat_yolo._now_for(kept)) <= saved.expires_at
    host.awake += saved.expires_at - host.wall()
    assert chat_yolo.live(SESSION) is False


def test_a_consent_ticket_is_judged_on_the_clock_read_after_its_grant_is_read(
    host: _SleepyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = aws_consent.Grant(
        "s3", "work", "eu-west-1", "123456789012", "arn:aws:iam::123456789012:user/me", "x"
    )

    def read_while_the_host_sleeps(service: str) -> aws_consent.Grant:
        host.asleep = aws_cli_sdk.TICKET_TTL_SECS
        return grant

    monkeypatch.setattr(aws_consent, "read_grant", read_while_the_host_sleeps)
    sdk = aws_cli_sdk.AwsCliSDK("cloud-app")
    expires = platform_compat.deadline_now() + aws_cli_sdk.TICKET_TTL_SECS
    ticket = aws_cli_sdk.ConsentTicket(
        "s3", "work", "eu-west-1", grant.account, grant.to_dict(), expires
    )
    sdk._tickets.add(ticket)
    refused = sdk._consent_refusal("s3", "work", "eu-west-1", ticket)
    assert refused == aws_cli_sdk.CONSENT_REQUIRED


@pytest.mark.parametrize("missing", ["constant", "call"])
def test_a_build_without_that_clock_reads_the_awake_clock(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """No such clock in the build, or a kernel that refuses it: ``time.monotonic()``, no raise."""
    sleepy = _SleepyHost()
    if missing == "constant":
        for name in ("CLOCK_BOOTTIME", "CLOCK_MONOTONIC"):
            vars(sleepy.module).pop(name, None)
    else:

        def refuse(clock_id: int) -> float:
            raise OSError(22, "Invalid argument")

        sleepy.module.clock_gettime = refuse
    monkeypatch.setattr(platform_compat, "time", sleepy.module)
    clock_id = platform_compat_runtime._deadline_clock_id()
    monkeypatch.setattr(platform_compat_runtime, "_DEADLINE_CLOCK_ID", clock_id)
    sleepy.asleep = 60.0
    assert clock_id is None
    assert platform_compat_runtime.deadline_now() == sleepy.awake


@pytest.mark.skipif(
    not (sys.platform.startswith("linux") or sys.platform == "darwin"),
    reason="only Linux and macOS read a clock other than time.monotonic()",
)
def test_linux_picks_clock_boottime_and_macos_clock_monotonic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Of the two clocks, each platform picks the one that counts a suspend there."""
    boottime, monotonic = _COUNTS_SLEEP + 1, _COUNTS_SLEEP + 2
    sleepy = _SleepyHost()
    sleepy.module.CLOCK_BOOTTIME = boottime
    sleepy.module.CLOCK_MONOTONIC = monotonic
    monkeypatch.setattr(platform_compat, "time", sleepy.module)
    expected = boottime if sys.platform.startswith("linux") else monotonic
    assert platform_compat_runtime._deadline_clock_id() == expected
