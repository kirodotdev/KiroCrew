"""The account-level fields of a GetUsageLimits answer, mapped into Kiro Crew's own usage dict.

:func:`kiro_usage_api._map_response` reads the credit pool; this module reads the
rest of the answer: the plan name and reset date every reading carries
(:func:`plan_fields`), what the plan lets its user do at a limit
(:func:`plan_options`), the signed-in user's id (:func:`user_id_field`), and the plan
pool's time windows (:func:`with_windows`).

The wire names live only in :mod:`kiro_crew.usage_limit_contract`; what leaves here
is Kiro Crew's own shape, ``windows: [{"name", "percent", "resets_at"?}, ...]``
(``resets_at`` in whole epoch seconds, rounded up, absent while a window is not running), which
the dashboard reads without knowing any wire name.

A plan pool that carries windows is shown in the window UI, and that UI never shows
the monthly numbers: the reading keeps the windows and drops the monthly credit
fields (:data:`_MONTHLY_FIELDS`). A pool without windows is today's monthly reading,
unchanged. The service decides which by sending the windows or not, so a rollback is
the service's alone.

Imports only the standard library, the stdlib-only contract module and the
stdlib-only pause rule, so the usage client keeps its import-light boot path.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, TypeGuard

from kiro_crew import usage_limit_contract as contract

#: The monthly credit fields a reading with windows never carries: the window UI
#: shows no ``currentUsage``, ``usageLimit`` or ``nextDateReset``.
_MONTHLY_FIELDS = (
    "credits_used",
    "credits_plan",
    "credits_overage",
    "credits_covered",
    "credits_no_limit",
    "percentage",
    "resets",
)
#: The balances beside the plan (``kiro_usage_api._balance_fields``). A reading with
#: windows takes them from its own *balances* alone, never from the monthly reading:
#: the monthly sums also count credits that have expired.
_BALANCE_FIELDS = (
    "bonus_credits",
    "bonus_used",
    "bonus_limit",
    "bonus_label",
    "add_on_credits",
    "credit_pool",
    "currency",
    "extra_credits",
)
#: The longest plan name published, as for the credit pool's own fields.
_MAX_PLAN_CHARS = 100

#: The clock a window's reset is judged against (epoch seconds).
_now = time.time


def names_reading(usage: object) -> TypeGuard[dict[str, Any]]:
    """True when *usage* carries a reading of one account: a credit plan or a usage window.

    Read from the content alone, so the identity checks (whose reading this is, and
    whether it may be served to the sign-in now) judge a cached windows reading too.
    """
    if not isinstance(usage, dict):
        return False
    return _credit_reading(usage) or bool(usage.get("windows"))


def _credit_reading(usage: dict[str, Any]) -> bool:
    """True when *usage* carries a credit plan, or a shared pool's used amount with no limit."""
    return usage.get("credits_plan") is not None or (
        usage.get("credits_no_limit") is True and usage.get("credits_used") is not None
    )


def has_reading(usage: object) -> TypeGuard[dict[str, Any]]:
    """True when *usage* is a reading to keep, preserve or publish (:func:`names_reading`)."""
    return names_reading(usage)


def plan_fields(data: Mapping[str, Any]) -> dict[str, object]:
    """The plan name (``plan``) and the next reset date (``resets``) of an answer.

    Only a non-empty string may reach the dashboard as ``plan``: an object or array
    would be cached and handed to React, crashing the usage UI. ``resets`` is the
    ``nextDateReset`` epoch as a UTC ``YYYY-MM-DD`` date, omitted when unreadable.
    """
    out: dict[str, object] = {}
    sub = data.get("subscriptionInfo")
    if not isinstance(sub, Mapping):
        sub = {}
    plan_name = sub.get("subscriptionTitle") or sub.get("type")
    if isinstance(plan_name, str) and plan_name:
        out["plan"] = plan_name[:_MAX_PLAN_CHARS]
    ts = data.get("nextDateReset")
    if ts is not None:
        try:
            out["resets"] = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError, OverflowError, TypeError):
            pass
    return out


def plan_options(data: Mapping[str, Any]) -> dict[str, object]:
    """What the plan lets its user do once a limit is reached: ``can_upgrade``, ``can_buy_add_ons``.

    Each is ``True`` only when the service says so and absent otherwise, so an answer
    that says nothing offers nothing.
    """
    sub = data.get(contract.SUBSCRIPTION_KEY)
    if not isinstance(sub, Mapping):
        return {}
    out: dict[str, object] = {}
    if sub.get(contract.UPGRADE_CAPABILITY_KEY) == contract.UPGRADE_CAPABLE:
        out["can_upgrade"] = True
    if sub.get(contract.ADD_ON_CAPABILITY_KEY) == contract.ADD_ON_CAPABLE:
        out["can_buy_add_ons"] = True
    return out


def window_fields(windows: list[contract.UsageWindowReading]) -> list[dict[str, object]]:
    """*windows* as the dashboard's bars, in the service's order."""
    out: list[dict[str, object]] = []
    for window in windows:
        # Rounded for display, but never up to the limit: a window short of 100%
        # is not spent, and the pause rule reads this value.
        shown = round(window.percent, 1) if window.spent else min(round(window.percent, 1), 99.9)
        bar: dict[str, object] = {"name": window.name, "percent": shown}
        if window.reset_at is not None:
            bar["resets_at"] = math.ceil(window.reset_at)
        out.append(bar)
    return out


def with_windows(
    mapped: dict | None, data: object, pool: object, balances: Mapping[str, object] | None = None
) -> dict | None:
    """*mapped* (the credit reading, or ``None``) shown through *pool*'s windows, when it has any.

    *pool* is the ``usageBreakdownList`` entry the credit reading was read from (the
    plan pool), ``None`` when the answer has none. With no windows, *mapped* is
    returned unchanged. With windows, the reading keeps everything but the monthly
    numbers and the monthly balances, takes *balances* instead (the bonuses, the packs
    with each one listed, the credits that can pay, the shared pool and the currency)
    and gains ``windows`` and :func:`plan_options`; with windows and no credit reading,
    those ARE the reading. No side effect: the pause rule learns the windows only once
    the reading is published (``sessions._publish_usage``).
    """
    windows = contract.usage_windows_of(pool, _now()) or []
    if not windows or not isinstance(data, Mapping):
        return mapped
    base = mapped if mapped is not None else {"source": "api", **plan_fields(data)}
    reading = {k: v for k, v in base.items() if k not in (*_MONTHLY_FIELDS, *_BALANCE_FIELDS)}
    reading.update(balances or {})
    reading.update(plan_options(data))
    reading["windows"] = window_fields(windows)
    return reading


#: The longest user id published; an Identity Center id is under 60 characters.
_MAX_USER_ID_CHARS = 128
#: The characters a published user id may hold. An Identity Center id reads
#: ``d-<directory>.<uuid>``; anything else in the answer is not shown.
_USER_ID_RE = re.compile(r"[A-Za-z0-9._:@+=/-]+")


def user_id_field(data: object) -> dict[str, str]:
    """``{"user_id": ...}`` from an answer's ``userInfo.userId``, ``{}`` when it has none.

    The id the Kiro IDE shows under "User ID" on its account panel, so a user can
    hand the same id to support from either product. It names the account, not a
    credential. The answer is untrusted: only a short string of id characters is
    kept.
    """
    info = data.get("userInfo") if isinstance(data, Mapping) else None
    uid = info.get("userId") if isinstance(info, Mapping) else None
    if isinstance(uid, str) and len(uid) <= _MAX_USER_ID_CHARS and _USER_ID_RE.fullmatch(uid):
        return {"user_id": uid}
    return {}


def window_lines(usage: Mapping[str, Any]) -> list[str]:
    """The chat ``/usage`` lines for *usage*'s windows, ``[]`` when it has none.

    One ``- <name>: <n>% used, resets <UTC time>`` line per window, in the order
    :func:`window_fields` published, with the service's own name; a window that is
    not running says it starts with the next request.
    """
    lines: list[str] = []
    windows = usage.get("windows")
    entries = [w for w in windows if isinstance(w, Mapping)] if isinstance(windows, list) else []
    for bar in entries:
        name, percent = bar.get("name"), bar.get("percent")
        if not isinstance(name, str) or isinstance(percent, bool):
            continue
        if not isinstance(percent, (int, float)):
            continue
        reset = bar.get("resets_at")
        if isinstance(reset, int) and not isinstance(reset, bool) and reset <= _now():
            # Reset since the reading: the window is not running until the next one.
            percent, reset = 0, None
        line = f"- {name}: {percent:g}% used"
        when = ""
        if isinstance(reset, int) and not isinstance(reset, bool):
            try:
                when = datetime.fromtimestamp(reset, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            except (ValueError, OSError, OverflowError):
                when = ""
        line += f", resets {when}" if when else ", starts with your next request"
        lines.append(line)
    return lines
