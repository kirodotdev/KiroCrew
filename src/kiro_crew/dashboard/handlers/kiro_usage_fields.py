"""The account-level fields of a GetUsageLimits answer, mapped into Kiro Crew's own usage dict.

:func:`kiro_usage_api._map_response` reads the credit pool; this module reads the
rest of the answer: the plan name and reset date every reading carries
(:func:`plan_fields`), the signed-in user's id (:func:`user_id_field`), and the usage windows and add-on pack the service may report
(:func:`with_windows`).

The wire names of the windows are assumed and live only in
:mod:`kiro_crew.usage_limit_contract`; what leaves here is Kiro Crew's own shape,
``windows: [{"window", "percent", "resets_at"?}, ...]`` and ``pack: {"percent",
"resets_at"?}`` (``resets_at`` in whole epoch seconds), which the dashboard reads
without knowing any wire name. A pack entry is assumed to carry the same percent and
reset keys as a window entry.

Windows are read only while the ``usage_limit_windows`` Feature Preview is on. With it
off, or with an answer that carries none, the usage dict is exactly what it was without
this module. With it on, an answer whose credit pool has no limit but which reports
windows is a reading of those windows, not "a plan with no credit limit".

Imports only the standard library and the stdlib-only contract module, so the usage
client keeps its import-light boot path.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, TypeGuard

from kiro_crew import usage_limit_contract as contract

#: The most windows one reading keeps; the service reports a handful at most.
_MAX_WINDOWS = 8
#: The highest share used a bar is drawn for: past ten times the limit is a
#: malformed answer, not a reading. The dashboard applies the same bound.
_MAX_PERCENT = 1_000.0
#: The longest plan name published, as for the credit pool's own fields.
_MAX_PLAN_CHARS = 100

#: The clock a window's reset is judged against (epoch seconds).
_now = time.time


def names_reading(usage: object) -> TypeGuard[dict[str, Any]]:
    """True when *usage* carries a reading of one account: a credit plan or a usage window.

    Read from the content alone, whatever the ``usage_limit_windows`` preview says, so
    the identity checks (whose reading this is, and whether it may be served to the
    sign-in now) judge a cached windows reading even after the preview is turned off.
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
    """True when *usage* is a reading to keep, preserve or publish.

    A credit plan, or a shared pool's used amount with no limit, always is; a
    reading of usage windows alone is only while the ``usage_limit_windows``
    preview is on, so once it is off a cached windows-only reading is not kept and
    the next refresh replaces it. Whose reading it is stays :func:`names_reading`'s
    question.
    """
    if not names_reading(usage):
        return False
    return _credit_reading(usage) or contract.usage_limit_windows_on()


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


def _bar(percent: object, reset_at: float | None) -> dict[str, object] | None:
    """A share used and its reset as the dashboard's bar, ``None`` when there is no share."""
    if isinstance(percent, bool) or not isinstance(percent, (int, float)):
        return None
    if not (math.isfinite(percent) and 0 <= percent <= _MAX_PERCENT):
        return None
    bar: dict[str, object] = {"percent": round(float(percent), 1)}
    if reset_at is not None:
        bar["resets_at"] = int(reset_at)
    return bar


def window_fields(data: Mapping[str, Any], now: float) -> dict[str, object]:
    """The ``windows`` and ``pack`` fields of an answer, ``{}`` when it reports no window.

    An entry the contract cannot place (no known window name) or that gives no share
    used is skipped. A pack is kept only beside at least one window, so a pack alone
    never turns an answer into a reading.
    """
    entries = data.get(contract.USAGE_WINDOWS_KEY)
    if not isinstance(entries, list):
        return {}
    windows: list[dict[str, object]] = []
    for entry in entries:
        if len(windows) >= _MAX_WINDOWS:
            break
        window = contract.limit_window_from_usage_entry(entry, now)
        bar = _bar(window.percent, window.reset_at) if window is not None else None
        if window is not None and bar is not None:
            windows.append({"window": window.window.value, **bar})
    if not windows:
        return {}
    out: dict[str, object] = {"windows": windows}
    pack = data.get(contract.USAGE_PACK_KEY)
    if isinstance(pack, Mapping):
        pack_bar = _bar(
            pack.get(contract.USAGE_WINDOW_PERCENT_KEY),
            contract.reset_at_from_wire(
                pack.get(contract.USAGE_WINDOW_RESET_KEY),
                now,
                max_ahead=contract.USAGE_RESET_MAX_AHEAD_SECS,
            ),
        )
        if pack_bar is not None:
            out["pack"] = pack_bar
    return out


def with_windows(mapped: dict | None, data: object) -> dict | None:
    """*mapped* (the credit reading, or ``None``) with the answer's usage windows added.

    Unchanged while the ``usage_limit_windows`` preview is off or when *data* reports
    no window. With windows and no credit reading, the windows ARE the reading: a dict
    with ``source``, the plan fields and the windows, and no ``credits_*`` key.
    """
    if not isinstance(data, Mapping) or not contract.usage_limit_windows_on():
        return mapped
    fields = window_fields(data, _now())
    if not fields:
        return mapped
    if mapped is None:
        return {"source": "api", **plan_fields(data), **fields}
    return {**mapped, **fields}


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


#: How the chat's local ``/usage`` names each window kind this module publishes.
_WINDOW_NAMES = {"five_hour": "5-hour", "weekly": "Weekly", "monthly": "Monthly"}


def window_lines(usage: Mapping[str, Any]) -> list[str]:
    """The chat ``/usage`` lines for *usage*'s windows and pack, ``[]`` when it has none.

    One ``- <window> limit: <n>% used, resets <UTC time>`` line per window, then the
    pack, read from the fields :func:`window_fields` published.
    """
    lines: list[str] = []
    windows = usage.get("windows")
    entries = [w for w in windows if isinstance(w, Mapping)] if isinstance(windows, list) else []
    pack = usage.get("pack")
    named = [(f"{_WINDOW_NAMES.get(str(w.get('window')), 'Usage')} limit", w) for w in entries]
    if entries and isinstance(pack, Mapping):
        named.append(("Add-on pack", pack))
    for name, bar in named:
        percent = bar.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            continue
        line = f"- {name}: {percent:g}% used"
        reset = bar.get("resets_at")
        if isinstance(reset, int) and not isinstance(reset, bool):
            try:
                when = datetime.fromtimestamp(reset, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            except (ValueError, OSError, OverflowError):
                when = ""
            if when:
                line += f", resets {when}"
        lines.append(line)
    return lines
