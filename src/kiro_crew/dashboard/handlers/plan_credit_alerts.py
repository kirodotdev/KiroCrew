"""Plan-credit alerts: one notice when the credits used cross a percentage the user set.

A second notice (``telemetry.day_spike_factor``, 0 = off, :func:`decide_spike`) tells once
per day, in the configured ``timezone`` (else the machine's), when today's credits run
that many times the recent daily average. They are the machine's credits, so the told
day sits at the top of the record as ``spike_day``.

``telemetry.plan_alert_pcts`` lists the percentages of the plan's credits that matter
(for example ``[50, 80, 100]``); the default is empty, which turns the feature off.
After each usage refresh the reading published for the top-bar pill is compared with
that list. Each percentage notifies once per plan period and account: a notice names
the highest percentage newly crossed, and the lower ones crossed in the same step are
marked as told, so a jump from 40 to 85 percent is one notice, not two.

What was told is kept in ``plan-credit-alerts.json`` under the config directory, so a restart
does not tell the same crossing again. The record keeps one entry per account, under a
digest of the account (:func:`account_key`, so no e-mail or user id is stored), for at
most :data:`MAX_ACCOUNTS` accounts. Each entry holds the plan period and the
percentages told in it. A new plan period (the reading's ``resets`` date changes) starts
that account's list over, and a used-credit count that falls back under a told
percentage makes that percentage tellable again. A reading with no ``resets`` date says
nothing of the period: it stays in the one the entry holds, and an entry that holds no
date yet takes the next dated reading's date without starting over. One account's
crossings never silence another's, and a switch to another account and back does not
tell the first account's crossings again.

Only a current reading that names its account counts: an unavailable one, a stale one
dimmed after a failed refresh, one without a plan size, or one that names no account
neither notifies nor changes what was told. Evaluations claim a crossing one at a time
(:data:`_record_lock`), so two refreshes that finish together tell it once. A record
that is there but cannot be read, or cannot be written, skips that refresh's check
and is left as it is, with one warning logged: nothing told is forgotten, the next
refresh tries again, and a record that stays unreadable sends no alert until it is
fixed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard.handlers.usage import daily_credits, usage_day, usage_zone
from kiro_crew.notifications.bus import NotificationPayload

logger = logging.getLogger("kiro_crew.dashboard.plan_credit_alerts")

#: Where the told percentages are kept, beside ``config.json``.
STATE_FILE = "plan-credit-alerts.json"
#: The most accounts the record keeps; a new one past this drops the least recently told.
MAX_ACCOUNTS = 16
#: Notification channel and group: the existing agent channel, one group for all crossings.
CHANNEL = "system.agent"
GROUP_KEY = "plan-credit-alert"
TITLE = "Plan credits"
SPIKE_TITLE = "Credits above your usual"
#: The days before today the spike average looks at, and the fewest of them that must have used credits.
SPIKE_BASELINE_DAYS = 7
SPIKE_MIN_BASELINE_DAYS = 3
#: Today's credits must reach this much, so a quiet week's small numbers never read as a spike.
SPIKE_MIN_CREDITS = 5.0
#: Held across each evaluation's read, decision and write of the record. Evaluations run
#: on worker threads (``asyncio.to_thread``), so a thread lock is what makes claiming a
#: crossing one step: a second evaluation reads the record only after the first stored it.
_record_lock = threading.Lock()


def _state_path() -> Path:
    return config_dir() / STATE_FILE


def _read_record(path: Path) -> dict[str, Any]:
    """What was told, or an empty record for a missing file or one that is not JSON.

    The read goes through :func:`read_bytes_with_retry`, which waits out a Windows
    sharing violation when called off the event loop, the way the write does. Any other
    read failure (the file is there but cannot be opened) raises, so the caller does not
    rewrite the record from an empty read and drop what the other accounts were told.
    """
    try:
        record = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _number(value: object) -> float | None:
    """*value* as a finite non-negative number, else ``None`` (a bool is not a number)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _text(value: object) -> str:
    """*value* when it is a string, else ``""``."""
    return value if isinstance(value, str) else ""


def account_key(usage: dict[str, Any], *, vault_fp: str = "", user_id: str | None = None) -> str:
    """A digest naming the account *usage* was read for, or ``""`` when nothing names it.

    The identity the usage refresh publishes a reading under: the fingerprint of Crew's
    own sign-in for a reading taken from it (*vault_fp*), otherwise the IdC userId kept
    beside the reading (*user_id*) with the e-mail and ``start_url`` the reading carries.
    Hashed, so the record holds no e-mail or user id.
    """
    if vault_fp:
        parts = ["vault", vault_fp]
    else:
        parts = ["cli", _text(user_id), _text(usage.get("email")), _text(usage.get("start_url"))]
        if not any(parts[1:]):
            return ""
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def decide(
    usage: dict[str, Any], pcts: list[float], record: dict[str, Any], *, account: str
) -> tuple[str | None, dict[str, Any]]:
    """The notice text to send, if any, and the record to keep.

    Pure: no I/O. ``record`` is ``{"account": str, "period": str, "told": [percent, ...]}``
    as stored, and ``account`` is the reading's :func:`account_key`. A reading that cannot
    be judged, one whose ``account`` is ``""`` included, returns ``(None, record)`` untouched.
    """
    used, plan = _number(usage.get("credits_used")), _number(usage.get("credits_plan"))
    if not account:
        return None, record
    if not usage.get("credits_plan") or usage.get("stale") or used is None or not plan:
        return None, record
    percent = used / plan * 100
    period = str(usage.get("resets") or "")
    held = record.get("period") if record.get("account") == account else ""
    if not period and isinstance(held, str):
        period = held  # no date: the reading is in the period the entry holds
    told = [t for t in record.get("told", []) if isinstance(t, (int, float))]
    # An entry that holds no date yet ("") takes this reading's date without starting over.
    if record.get("account") != account or held not in ("", period):
        # What another account, or another period, was told says nothing about this one.
        told = []
    # A count that fell back under a told percentage (a refund, or a reset the
    # `resets` date did not show) makes that percentage tellable again.
    told = [t for t in told if t <= percent]
    crossed = [p for p in pcts if p <= percent and p not in told]
    kept = {"account": account, "period": period, "told": sorted(set(told) | set(crossed))}
    if not crossed:
        return None, kept
    top = max(crossed)
    shown = f"{percent:.0f}" if percent >= 10 else f"{percent:.1f}"
    text = (
        f"You have used {shown}% of your plan credits ({used:,.10g} of {plan:,.10g}), "
        f"which is past your {top:g}% alert."
    )
    return text, kept


def _shown(value: float) -> str:
    """*value* to the digits a notice needs: whole from 10 up, one decimal below."""
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}"


def decide_spike(
    days: dict[str, float], today: str, factor: float, told_day: str
) -> tuple[str | None, str]:
    """The spike notice to send, if any, and the day to keep as told. Pure: no I/O.

    *days* is :func:`daily_credits`. The baseline is the mean of the days among the
    :data:`SPIKE_BASELINE_DAYS` before *today* that used credits, at least
    :data:`SPIKE_MIN_BASELINE_DAYS` of them; today tells once at *factor* times it and at
    least :data:`SPIKE_MIN_CREDITS`."""
    try:
        first = date.fromisoformat(today)
    except ValueError:
        return None, told_day
    prior = (
        _number(days.get((first - timedelta(n)).isoformat()))
        for n in range(1, SPIKE_BASELINE_DAYS + 1)
    )
    used = [v for v in prior if v]
    now = _number(days.get(today)) or 0.0
    if not factor > 0 or told_day == today or len(used) < SPIKE_MIN_BASELINE_DAYS:
        return None, told_day
    average = sum(used) / len(used)
    if now < max(factor * average, SPIKE_MIN_CREDITS):
        return None, told_day
    text = (
        f"Today you have used {_shown(now)} credits, {now / average:.1f} times "
        f"your recent daily average of {_shown(average)}."
    )
    return text, today


def _today() -> str:
    """Today's usage day, in the zone :func:`daily_credits` keys its days in."""
    return usage_day(datetime.now(), usage_zone()).isoformat()


def _evaluate_spike(factor: float) -> str | None:
    """Blocking part: read the daily credits, then claim today under :data:`_record_lock`."""
    try:
        # Whole 24-hour days back from now: two over the baseline keep its first local day
        # whole when a clock change made a day 25 hours long.
        days = daily_credits(SPIKE_BASELINE_DAYS + 2)
    except Exception:  # noqa: BLE001 - the spike check is best effort
        logger.warning("Plan credit alert: cannot read the daily credits", exc_info=True)
        return None
    today = _today()
    if decide_spike(days, today, factor, "")[0] is None:
        return None  # nothing to tell today, so the record need not be read
    path = _state_path()
    with _record_lock:
        try:
            record = _read_record(path)
        except OSError:
            logger.warning("Plan credit alert: cannot read what was told", exc_info=True)
            return None
        text, day = decide_spike(days, today, factor, _text(record.get("spike_day")))
        if text is None:
            return None
        try:
            atomic_write(path, json.dumps({**record, "spike_day": day}), restrict_to_owner=True)
        except OSError:
            logger.warning("Plan credit alert: cannot store what was told", exc_info=True)
            return None
    return text


def _evaluate(usage: dict[str, Any], account: str) -> list[tuple[str, str]]:
    """Read the settings once, run each check that is on: ``(title, text)`` per notice."""
    telemetry = KiroCrewConfig.load().telemetry
    notices = []
    if telemetry.plan_alert_pcts:
        text = _evaluate_pcts(usage, account, telemetry.plan_alert_pcts)
        notices += [(TITLE, text)] if text else []
    # The loader floors the factor at 0, so any value above it is a real factor.
    if telemetry.day_spike_factor > 0:
        text = _evaluate_spike(telemetry.day_spike_factor)
        notices += [(SPIKE_TITLE, text)] if text else []
    return notices


def _evaluate_pcts(usage: dict[str, Any], account: str, pcts: list[float]) -> str | None:
    """Read, decide and store the percentage record as one step.

    The file holds one entry per account (``{"accounts": {digest: entry}}``), and only
    this reading's account entry is decided and rewritten, so a switch to another
    account and back finds the first account's crossings still told.
    """
    path = _state_path()
    with _record_lock:
        try:
            record = _read_record(path)
            stored = record.get("accounts")
        except OSError:
            # Unable to see what was told: skip this check rather than forget it all.
            logger.warning("Plan credit alert: cannot read what was told", exc_info=True)
            return None
        accounts = dict(stored) if isinstance(stored, dict) else {}
        entry = accounts.get(account)
        entry = entry if isinstance(entry, dict) else {}
        text, kept = decide(usage, list(pcts), entry, account=account)
        if kept != entry:
            # The newest entry goes last, so the oldest is the one a full map drops.
            accounts.pop(account, None)
            accounts[account] = kept
            while len(accounts) > MAX_ACCOUNTS:
                accounts.pop(next(iter(accounts)))
            try:
                atomic_write(
                    path, json.dumps({**record, "accounts": accounts}), restrict_to_owner=True
                )
            except OSError:
                # Unable to remember: skip this notice rather than repeat it every refresh.
                logger.warning("Plan credit alert: cannot store what was told", exc_info=True)
                return None
    return text


async def enabled() -> bool:
    """True when ``telemetry.plan_alert_pcts`` lists a percentage or ``day_spike_factor`` is set.

    Never raises. The settings are read off the loop, and ones that cannot be read are off.
    """
    try:
        telemetry = await asyncio.to_thread(lambda: KiroCrewConfig.load().telemetry)
    except Exception:  # noqa: BLE001 - an unreadable setting reads as off
        logger.debug("Plan credit alert: the setting could not be read", exc_info=True)
        return False
    return bool(telemetry.plan_alert_pcts) or telemetry.day_spike_factor > 0


async def notify_if_crossed(
    state: Any, usage: dict[str, Any], *, vault_fp: str = "", user_id: str | None = None
) -> None:
    """Send the notice for a newly crossed percentage, once per account. Best effort, never raises.

    *vault_fp* and *user_id* are the identity the reading was published under, as the usage
    cache keeps it beside the reading; with the reading's own e-mail and ``start_url`` they
    name the account the record is kept for (:func:`account_key`).
    """
    try:
        account = account_key(usage, vault_fp=vault_fp, user_id=user_id)
        notices = await asyncio.to_thread(_evaluate, usage, account)
        bus = getattr(state, "notification_bus", None)
        for title, text in notices:
            if bus is None:
                break
            bus.push(
                NotificationPayload(
                    source="system",
                    channel=CHANNEL,
                    kind="agent",
                    title=title,
                    body=text,
                    group_key=GROUP_KEY,
                    waits_on_person=True,
                )
            )
    except Exception:  # noqa: BLE001 - an alert miss must not break the usage refresh
        logger.warning("Plan credit alert failed", exc_info=True)
