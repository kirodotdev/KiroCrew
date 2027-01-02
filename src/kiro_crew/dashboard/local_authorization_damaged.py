"""One damaged row of the grant record: a grant or a request that is no object, or in which
a field that says whose it is, what it may do, until when, or whether it was revoked cannot be
read. A field only shown to people, one a build does not know and one an older build did not
write damage nothing.

It costs the owner nothing but itself. :func:`set_apart` takes the damaged rows out of the
record as it is read, so whoever looks a grant or a request up finds none and refuses, and
whoever walks them all meets only whole ones. The few that must see a damaged row ask for it
here: the owner's list, what revokes a grant, and what keeps a grant's data until it is
revoked. Every write puts the damaged rows back as they were.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping
from typing import Any, Final, TypeGuard

#: Where :func:`set_apart` puts the damaged rows. It is never written.
APART: Final = "damaged"
#: What the owner reads after the app's name.
_NOTE: Final = "(damaged record: revoke it)"
_OWNER_REMOTE: Final = "owner_remote"
#: The kinds whose record names one, and the field only such a record holds.
_KIND_FIELDS: Final = {"installed": "app", "entry": "secret_sha256", _OWNER_REMOTE: "secret_sha256"}
_REQUEST_STATUSES: Final = ("pending", "approved", "denied", "code_issued", "exchanged")


class GrantDamaged(ValueError):
    """The owner asked to change a damaged grant: it can only be revoked."""

    #: What the owner is told.
    MESSAGE: Final = "this grant's record is damaged and its app can use nothing; revoke it"

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


def readable_time(value: Any) -> TypeGuard[float]:
    """Whether *value* is a time a record can hold: a finite number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer no float holds
        return False


def record_int(value: Any) -> int:
    """A record's time as an integer; a value ``int()`` cannot take (too big, infinite, NaN,
    not a number) raises ``ValueError``, which readers treat as an unreadable record."""
    try:
        return int(value)
    except (OverflowError, ValueError, TypeError) as exc:
        raise ValueError("unreadable record time") from exc


def _texts(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    for one in value:  # no generator: every request's check reads every row
        if not isinstance(one, str):
            return False
    return True


def _objects(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(one, dict) for one in value)


def _bots(value: Any) -> bool:
    return isinstance(value, dict) and _texts(value.get("ids", []))


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def kind_of(row: Any) -> str | None:
    """The kind *row* names, ``local`` for one that names none and holds nothing only
    another kind holds, ``None`` when it cannot be told."""
    if not isinstance(row, dict) or not row:
        return None
    kind = row.get("kind", "local")
    if kind == "local":
        return None if "app" in row or "secret_sha256" in row else "local"
    return kind if isinstance(kind, str) and kind in _KIND_FIELDS else None


def whole_grant(row: Any) -> TypeGuard[dict[str, Any]]:
    """Whether what *row* says of whose it is, what it may do and until when can be read.
    One revoked, or of a status a later build may write, gives nothing, so nothing more of
    it is looked at. Not judged: ``client_name``, ``created_at`` and ``pause``, which are
    only shown, a field its kind does not use, and what readers take for not given when it
    cannot be read (``memory``, ``memory_global``, ``chat_titles``, the terms, member ids)."""
    if not isinstance(row, dict) or not isinstance(row.get("status"), str):
        return False
    if row["status"] not in ("active", "paused"):
        return True
    kind = kind_of(row)
    if kind is None or not (kind == "local" or isinstance(row.get(_KIND_FIELDS[kind]), str)):
        return False
    limit = row.get("rate_limit_per_minute")
    # Spelled out, not looped over: the check of every request reads every row.
    return (
        isinstance(row.get("namespace"), str)
        and isinstance(row.get("client_id"), str)
        and readable_time(row.get("expires_at"))
        and readable_time(row.get("refresh_expires_at"))
        and _texts(row.get("scopes"))
        and _texts(row.get("entitlements", []))
        and (kind not in ("local", "entry") or _bots(row.get("bots", {})))
        and (kind == "installed" or _objects(row.get("workspace_roots") or []))
        and (kind != "local" or _count(row.get("refresh_n")))
        and _count(row.get("renewals", 0))
        and (limit is None or (_count(limit) and limit > 0))
    )


def whole_request(rec: Any) -> TypeGuard[dict[str, Any]]:
    """Whether every field of *rec* that an answer or a grant depends on can be read, all but
    ``client_name`` and ``created_at``, which are only shown. One that is not whole is no
    request to anybody, and the next write drops it unless it led to a grant."""
    if not isinstance(rec, dict) or rec.get("status") not in _REQUEST_STATUSES:
        return False
    answered = rec["status"] not in ("pending", "denied")
    return (
        all(
            isinstance(rec.get(field), str)
            for field in ("user_code", "client_id", "redirect_uri", "namespace")
        )
        and all(isinstance(rec.get(field), str) for field in ("state", "code_challenge"))
        and all(readable_time(rec.get(field)) for field in ("expires_at", "asked_at"))
        and all(_texts(rec.get(field, [])) for field in ("bots", "workspace_roots"))
        and _texts(rec.get("scopes"))
        and all(isinstance(rec.get(field, ""), str) for field in ("code_hash", "grant_id"))
        and readable_time(rec.get("code_expires_at", 0))
        and (rec["status"] != "code_issued" or {"code_hash", "code_expires_at"} <= set(rec))
        and (not answered or _texts(rec.get("granted_scopes")))
        and _texts(rec.get("granted_bots", []))
        and isinstance(rec.get("granted_bot_member_ids", {}), dict)
        and _objects(rec.get("granted_workspace_roots", []))
    )


def set_apart(record: dict[str, Any]) -> None:
    """Take the damaged rows out of *record*'s grants and requests."""
    apart: dict[str, dict[str, Any]] = {}
    for part, whole in (("grants", whole_grant), ("requests", whole_request)):
        apart[part] = {key: row for key, row in record[part].items() if not whole(row)}
        for key in apart[part]:
            del record[part][key]
    record[APART] = apart


def set_apart_in(state: Mapping[str, Any], part: str) -> dict[str, Any]:
    """The damaged rows of *state*'s *part*, ``grants`` or ``requests``, by id."""
    return state.get(APART, {}).get(part, {})


def rows(state: Mapping[str, Any], part: str) -> dict[str, Any]:
    """Every row of *state*'s *part*, the damaged ones too."""
    return {**state[part], **set_apart_in(state, part)}


def led_to(state: Mapping[str, Any], grants: Mapping[str, Any]) -> dict[str, Any]:
    """The damaged requests of *state* that led to one of *grants*."""
    return {
        request_id: rec
        for request_id, rec in set_apart_in(state, "requests").items()
        if isinstance(rec, dict)
        and isinstance(rec.get("grant_id"), str)
        and rec["grant_id"] in grants
    }


def to_revoke(state: Mapping[str, Any], grant_id: Any) -> dict[str, Any] | None:
    """Grant *grant_id* for a caller that revokes it and does nothing else with it, or
    ``None``. A damaged one becomes a row *state* can hold: its expiry when that can be
    read, any refresh token of it as one already used, and its kind. When the kind cannot be
    told it is ``owner_remote``, the one with the strictest rules."""
    if not isinstance(grant_id, str):
        return None
    broken = set_apart_in(state, "grants")
    if grant_id in broken:
        raw = broken.pop(grant_id)
        row = raw if isinstance(raw, dict) else {}
        kind = kind_of(raw) or _OWNER_REMOTE
        fresh = {"status": "paused", "kind": kind, "refresh_n": sys.maxsize}
        if readable_time(row.get("expires_at")):
            fresh["expires_at"] = row["expires_at"]
        state["grants"][grant_id] = fresh
    found: dict[str, Any] | None = state["grants"].get(grant_id)
    return found


def to_change(state: Mapping[str, Any], grant_id: str) -> dict[str, Any] | None:
    """Grant *grant_id* for a change that is no revoke, or ``None``. Raises
    :class:`GrantDamaged` for a damaged one."""
    if grant_id in set_apart_in(state, "grants"):
        raise GrantDamaged
    found: dict[str, Any] | None = state["grants"].get(grant_id)
    return found


def apps(state: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The damaged grants that name an installed App, by id."""
    return {
        grant_id: row
        for grant_id, row in set_apart_in(state, "grants").items()
        if isinstance(row, dict) and isinstance(row.get("app"), str)
    }


def outlasts(row: Any, now: float) -> bool:
    """Whether *row* has not expired. One whose expiry cannot be read has not: only the
    owner's revoke ends it."""
    ends = row.get("expires_at") if isinstance(row, Mapping) else None
    return not readable_time(ends) or ends > now


def started(row: Any) -> float:
    """When *row* began, 0 when that cannot be read: it is listed first."""
    began = row.get("created_at") if isinstance(row, Mapping) else None
    return began if readable_time(began) else 0


def shown_name(row: Mapping[str, Any]) -> str:
    """*row*'s app by the name it gave, or by its client id when that cannot be read."""
    name = row.get("client_name")
    return name if isinstance(name, str) else str(row["client_id"])


def shown_pause(row: Mapping[str, Any]) -> Mapping[str, Any]:
    """Who paused *row* and when; nothing when that cannot be read."""
    pause = row.get("pause")
    return pause if isinstance(pause, dict) else {}


def bot_ids(row: Mapping[str, Any]) -> list[str]:
    """The Bots *row* lists; none for a kind that keeps no list."""
    bots = row.get("bots", {})
    return list(bots.get("ids", ())) if _bots(bots) else []


def view(grant_id: str, grant: Any, namespace: str) -> dict[str, Any]:
    """A damaged *grant* as ``local_authorization._grant_view`` shows one: what can be read
    of it, and nothing in place of the rest. A status that cannot be read is ``paused``, a
    kind ``local``."""
    row: Mapping[str, Any] = grant if isinstance(grant, Mapping) else {}
    kind = kind_of(grant) or "local"

    def texts(field: str) -> list[str]:
        held = row.get(field)
        return [one for one in held if isinstance(one, str)] if isinstance(held, list) else []

    def text(field: str) -> str:
        held = row.get(field)
        return held if isinstance(held, str) else ""

    ends = row.get("expires_at")
    return {
        "grant_id": grant_id,
        "kind": kind,
        "namespace": namespace,
        "client_id": text("client_id"),
        "client_name": f"{text('client_name')} {_NOTE}".strip(),
        "scopes": texts("scopes"),
        "bots": {"mode": "all"} if kind == _OWNER_REMOTE else {"mode": "selected", "ids": []},
        "entitlements": texts("entitlements"),
        "memory": None,
        "chat_titles": None,
        "memory_global": False,
        "workspace_roots": [],
        "status": "active" if row.get("status") == "active" else "paused",
        "pause": None,
        "rate_limit_per_minute": None,
        "created_at": int(started(grant)),
        "expires_at": int(ends) if readable_time(ends) else 0,
    }


__all__ = [
    "APART",
    "GrantDamaged",
    "apps",
    "bot_ids",
    "kind_of",
    "led_to",
    "outlasts",
    "readable_time",
    "record_int",
    "rows",
    "set_apart",
    "set_apart_in",
    "shown_name",
    "shown_pause",
    "started",
    "to_change",
    "to_revoke",
    "view",
    "whole_grant",
    "whole_request",
]
