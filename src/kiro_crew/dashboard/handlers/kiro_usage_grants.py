"""The bonus credits and add-on packs of a GetUsageLimits answer: rows to draw, and what still pays.

:func:`kiro_usage_api._balance_fields` puts both into a reading. The rows
(:func:`bonus_rows`, :func:`add_on_credits`) are for the eye: they leave out a grant with no
usable name and are cut to a fixed length. Neither makes its credits unusable, so whether
extra credits can pay once a usage window is spent is answered from the service's own
amounts (:func:`paying`, published as ``extra_credits``), and the dashboard reads that
answer instead of inferring one from the rows.

A reading of usage windows counts what is left to spend, so an expired grant is not in it.
The monthly view counts every grant the service lists. Imports only the standard library
and the stdlib-only contract module.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from kiro_crew import usage_limit_contract as contract

# Range guard: reject absurd numbers so a corrupt/hostile response can't render
# as a wild figure. An individual plan is in the thousands, but a shared credit
# pool (500 credits per seat a month) can give one user a limit, or a month's
# use, past a million. A billion credits is far above any one account, keeps
# every figure it accepts below 2**53 (so a whole figure stays exact in the
# browser), and still rejects an int32-max "unlimited" placeholder
# (2,147,483,647). The overage rate, overage charges and bonus grants share it.
MAX_CREDITS = 1_000_000_000.0
#: The most bonus rows a reading carries, and the longest name of one.
_MAX_BONUS_GRANTS = 32
_MAX_BONUS_NAME_CHARS = 100
#: Longest ``days_left`` a nested grant reports, matching the text parser's bound.
_MAX_BONUS_DAYS_LEFT = 3_650
#: ``resourceType`` markers of a bonus-like pool listed beside the plan. The exact label
#: is not documented, so an unrelated quota (e.g. TOKEN) matches none of them.
_BONUS_MARKERS = ("FREE_TRIAL", "FREETRIAL", "TRIAL", "BONUS", "PROMO", "GIFT", "WELCOME")


class Grant(NamedTuple):
    """A bonus or an add-on pack with readable amounts: its wire entry, credits used and granted."""

    entry: Mapping[str, Any]
    used: float
    total: float


def bounded(value: object) -> float | None:
    """Coerce to a finite float within the safe range, else None."""
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0 or f > MAX_CREDITS:
        return None
    return f


def _amounts(item: Mapping[str, Any], used_key: str, limit_key: str) -> dict[str, float]:
    """``used_amount`` and ``limit_amount``, money in the pool's currency, when *item* has both.

    The service owns the credit-to-money rate, so an amount is never computed here:
    an item without both fields stays in credits.
    """
    used, limit = bounded(item.get(used_key)), bounded(item.get(limit_key))
    if used is None or limit is None or limit <= 0:
        return {}
    return {"used_amount": used, "limit_amount": limit}


def _expiry(entry: Mapping[str, Any]) -> float:
    """When *entry* expires (``expiresAt``, epoch seconds), infinity when it does not say."""
    try:
        at = float(entry.get("expiresAt"))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return math.inf
    return at if math.isfinite(at) else math.inf


def _days_left(entry: Mapping[str, Any]) -> dict[str, object]:
    """``{"days_left"}``: whole days until *entry* expires, as kiro-cli's ``/usage`` counts them.

    Empty when the time is missing, unreadable, past or out of range.
    """
    at = _expiry(entry)
    days = math.floor((at - time.time()) / 86400) if at != math.inf else -1
    return {"days_left": days} if 0 <= days <= _MAX_BONUS_DAYS_LEFT else {}


def _entries(listed: object, *, windows: bool) -> list[dict]:
    """The entries of a grant or pack list; for a reading of *windows*, those not expired."""
    now = time.time()
    entries = listed if isinstance(listed, list) else []
    return [e for e in entries if isinstance(e, dict) and (not windows or _expiry(e) > now)]


def _bonus(entry: dict) -> Grant | None:
    """*entry* with its precise amounts, or the plain ones; ``None`` without a usable pair."""
    used = bounded(entry.get("currentUsageWithPrecision"))
    if used is None:
        used = bounded(entry.get("currentUsage"))
    limit = bounded(entry.get("usageLimitWithPrecision"))
    if limit is None:
        limit = bounded(entry.get("usageLimit"))
    if used is None or limit is None or limit <= 0:
        return None
    return Grant(entry, used, limit)


def bonus_grants(breakdowns: list[dict], credit: dict, *, windows: bool) -> list[Grant]:
    """Every active bonus of an answer, named or not: those nested under *credit*, then the pools beside it.

    A nested grant (``bonuses``) whose ``status`` is present and not ``ACTIVE`` is over.
    GetUsageLimits can also carry a promotional, welcome or free-trial pool as a breakdown
    entry of its own (:data:`_BONUS_MARKERS`), spent before the plan.
    """
    nested = [
        e
        for e in _entries(credit.get("bonuses"), windows=windows)
        if e.get("status") is None or str(e["status"]).upper() == "ACTIVE"
    ]
    pools = [b for b in breakdowns if b is not credit and _bonus_pool_type(b)]
    return [grant for e in (*nested, *pools) if (grant := _bonus(e)) is not None]


def _bonus_pool_type(entry: Mapping[str, Any]) -> str:
    """The ``resourceType`` of a breakdown entry that is a bonus pool, else ``""``."""
    rtype = str(entry.get("resourceType") or "").upper()
    return rtype if any(marker in rtype for marker in _BONUS_MARKERS) else ""


def bonus_rows(grants: list[Grant]) -> list[dict[str, object]]:
    """The rows drawn for *grants* (:func:`bonus_grants`): ``{"name", "used", "total"}`` and more.

    A nested grant names itself in ``displayName`` and carries its days left and money;
    ``bonusCode`` is a redemption code and is never shown. A pool is named by its title,
    its ``displayName`` or its type. A grant with no printable name has no row.
    """
    out: list[dict[str, object]] = []
    for entry, used, total in grants:
        pool = _bonus_pool_type(entry)
        name = entry.get("displayName")
        if pool:
            name = entry.get("title") or name or pool.replace("_", " ").title()
        if not isinstance(name, str) or not name or not name.isprintable():
            continue
        row: dict[str, object] = {
            "name": name[:_MAX_BONUS_NAME_CHARS],
            "used": used,
            "total": total,
        }
        if not pool:
            row.update(_days_left(entry))
            row.update(_amounts(entry, contract.USED_AMOUNT_KEY, contract.LIMIT_AMOUNT_KEY))
        out.append(row)
    return out[:_MAX_BONUS_GRANTS]


def _packs(entries: list[dict]) -> list[Grant]:
    """The packs with a readable used amount and a total above zero; the Kiro CLI drops the rest."""
    out: list[Grant] = []
    for pack in entries:
        used, total = bounded(pack.get("currentUsage")), bounded(pack.get("usageLimit"))
        if used is not None and total is not None and total > 0:
            out.append(Grant(pack, used, total))
    return out


def _pack_rows(packs: list[Grant]) -> list[dict[str, object]]:
    """The rows drawn for *packs*, in the order they are used, at most :data:`contract.MAX_ADD_ONS`.

    The packs in use come first, then the untouched, then the used up, and within each
    the soonest to expire. The cut is made in that order, so it never drops the pack in
    use; the dashboard shows what the sum holds beyond the rows.
    """

    def order(pack: Grant) -> tuple[int, float]:
        use = 2 if pack.used >= pack.total else 0 if pack.used > 0 else 1
        return use, _expiry(pack.entry)

    return [
        {
            "used": pack.used,
            "total": pack.total,
            **_days_left(pack.entry),
            **_amounts(pack.entry, contract.USED_AMOUNT_KEY, contract.LIMIT_AMOUNT_KEY),
        }
        for pack in sorted(packs, key=order)[: contract.MAX_ADD_ONS]
    ]


def _add_on_totals(entry: dict) -> dict[str, Any] | None:
    """An entry's ``addOnMetadata`` totals as ``{"left", "total"}``, plus money amounts when sent."""
    meta = entry.get(contract.ADD_ON_METADATA_KEY)
    if not isinstance(meta, dict):
        return None
    used = bounded(meta.get(contract.ADD_ON_TOTAL_USED_KEY))
    total = bounded(meta.get(contract.ADD_ON_TOTAL_LIMIT_KEY))
    if used is None or total is None or total <= 0:
        return None
    return {
        "left": max(total - min(used, total), 0.0),
        "total": total,
        **_amounts(
            meta, contract.ADD_ON_TOTAL_USED_AMOUNT_KEY, contract.ADD_ON_TOTAL_LIMIT_AMOUNT_KEY
        ),
    }


def _without(bar: dict[str, Any], expired: list[Grant]) -> dict[str, Any] | None:
    """A service total less the packs of it that have expired; ``None`` when no pack remains.

    The money amounts stay only while every pack taken out says its own.
    """
    out = dict(bar)
    for pack in expired:
        out["left"] = _rest(out["left"], max(pack.total - pack.used, 0.0))
        out["total"] = _rest(out["total"], pack.total)
        money = _amounts(pack.entry, contract.USED_AMOUNT_KEY, contract.LIMIT_AMOUNT_KEY)
        for key in ("used_amount", "limit_amount"):
            if key in out and key in money:
                out[key] = _rest(out[key], money[key])
            else:
                out.pop(key, None)
    return out if out["total"] > 0 else None


def _rest(whole: float, part: float) -> float:
    """*whole* less *part*, never below zero, without the last digits a float sum leaves behind."""
    return max(round(whole - part, 6), 0.0)


def _total_grants(left: float, listed: list[Grant]) -> list[Grant]:
    """The grants behind the *left* credits of a service total, given the packs it lists.

    Each listed pack brings its own expiry. What they do not account for is in packs the
    service left out, whose expiry is not known, so it is one more grant with none.
    """
    if left <= 0:
        return []
    beyond = _rest(left, sum(max(pack.total - pack.used, 0.0) for pack in listed))
    return [*listed, Grant({}, 0.0, beyond)] if beyond > 0 else listed


def add_on_credits(
    breakdowns: list[dict], *, windows: bool
) -> tuple[dict[str, Any] | None, list[Grant]]:
    """The add-on credit packs of an answer as one bar, and the grants behind it for :func:`paying`.

    The plan pool's own ``addOnMetadata`` totals win; another entry's, the organization's
    pool included, are never the user's. ``addOns[]`` lists at most five packs, so the sum
    is never read from them (:func:`_total_grants` matches the two).

    Otherwise the packs listed under ``overageCredits`` are summed: a credit-pool admin's
    "Buy more credits" shows there, beside a seat plan's own overage packs. They are the
    packs of the first entry that lists any, so a pool's entry and the user's share listing
    the same packs never count them twice; the caller puts the plan pool first.

    The bar is ``{"left", "total"}``, for a reading of *windows* with its ``packs``
    (:func:`_pack_rows`); ``None`` when there are no packs.
    """
    bar = _add_on_totals(breakdowns[0]) if breakdowns else None
    if bar is not None:
        listed = breakdowns[0][contract.ADD_ON_METADATA_KEY].get(contract.ADD_ONS_KEY)
        every = packs = _packs(_entries(listed, windows=False))
        if windows:
            now = time.time()
            packs = [pack for pack in every if _expiry(pack.entry) > now]
            bar = _without(bar, [pack for pack in every if _expiry(pack.entry) <= now])
        if bar is None:
            return None, []
        grants = _total_grants(bar["left"], packs)
    else:
        lists = (_packs(_entries(b.get("overageCredits"), windows=windows)) for b in breakdowns)
        grants = packs = next((found for found in lists if found), [])
        if not packs:
            return None, []
        bar = {
            "left": sum(max(pack.total - pack.used, 0.0) for pack in packs),
            "total": sum(pack.total for pack in packs),
        }
    if windows and packs:
        bar["packs"] = _pack_rows(packs)
    return bar, grants


def paying(bonuses: Iterable[Grant], packs: Iterable[Grant]) -> list[dict[str, object]]:
    """The kinds of credits that can pay, first used first: ``{"kind", "until"?}``.

    Kiro uses bonus credits before add-on packs. A kind is named when any of its grants has
    credits left and has not expired. ``until`` is when the last of those expires, in whole
    epoch seconds, rounded up, absent when one does not say.
    """
    now = time.time()
    out: list[dict[str, object]] = []
    for kind, grants in (("bonus", bonuses), ("add_on", packs)):
        ends = [_expiry(g.entry) for g in grants if g.used < g.total and _expiry(g.entry) > now]
        if not ends:
            continue
        last = max(ends)
        out.append({"kind": kind} if last == math.inf else {"kind": kind, "until": math.ceil(last)})
    return out
