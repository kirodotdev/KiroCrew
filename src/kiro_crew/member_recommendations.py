"""A Bot's recommendations: the stored list its owner reviews, and the checks that fill it.

A **recommendation** is one next step a Bot's Heartbeat found worth doing, with the
evidence behind it and the prompt that would do it. The Bot offers candidates
through its own ``recommendation_propose`` tool (``kirocrew-mate``) during a
Heartbeat wake; the gateway decides what is kept, never the model:

* A candidate is kept only when every check C1-C6 holds at save time
  (:func:`check_candidate`), and the model marked it ``confidence: high`` (C7,
  needed and never enough). A candidate that fails is dropped and counted by
  reason, never shown.
* At most :data:`MAX_KEPT_PER_ASK` are kept per ask, ranked by the replaceable
  :func:`kiro_crew.recommendation_scoring.score`, at most :data:`DAILY_KEPT_CAP`
  a day, and at most :data:`MAX_OPEN` stay open at once.
* An **ask** is a short window a Heartbeat wake opens (:func:`open_ask`), at most
  one per :data:`ASK_GAP_SECS`; the tool is refused outside one, so
  recommendations have no trigger of their own.

The record lives in the gateway-only ``member-records/member-recommendations/``
leaf (:mod:`kiro_crew.member_records`), which the OS sandbox masks and the agent
file tools refuse: the Bot can neither read nor change its own list except through
the tool. Only the owner's actions move a record out of ``open``.

Stable contract (the algorithm behind the checks and the ranking will change): the
record fields in :func:`_new_record`, the statuses in :data:`STATUSES`, the owner
actions in :data:`ACTIONS` and the tool's candidate shape in :func:`clean_candidate`.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from kiro_crew import recommendation_scoring

logger = logging.getLogger(__name__)

#: The record kind under ``member-records/`` (``member_records.RECORD_KINDS``).
RECORDS_DIR_NAME = "member-recommendations"

#: The Feature Preview the whole feature sits behind (``FEATURE_PREVIEW_FLAGS``).
PREVIEW = "bot_recommendations"

KINDS = ("task", "automate", "tidy")
EFFORTS = ("small", "medium", "large")
EVIDENCE_KINDS = ("goal", "key_result", "work_item")
#: The kinds that anchor a candidate to something the owner set or the Bot's own
#: work (C3). Every kind today is one; a kind added later (a session) need not be.
ANCHOR_KINDS = ("goal", "key_result", "work_item")

STATUS_OPEN = "open"
STATUS_LATER = "later"
STATUS_DISMISSED = "dismissed"
STATUS_EXPIRED = "expired"
STATUS_ACCEPTED = "accepted"
STATUS_HELPED = "helped"
STATUS_NOT_HELPED = "not_helped"
STATUSES = (
    STATUS_OPEN,
    STATUS_LATER,
    STATUS_DISMISSED,
    STATUS_EXPIRED,
    STATUS_ACCEPTED,
    STATUS_HELPED,
    STATUS_NOT_HELPED,
)
#: Waiting on the owner: counted against :data:`MAX_OPEN` and merged by dedupe.
WAITING = (STATUS_OPEN, STATUS_LATER)

ACTION_ACCEPT = "accept"
ACTION_LATER = "later"
ACTION_DISMISS = "dismiss"
ACTION_HELPED = "helped"
ACTION_NOT_HELPED = "not_helped"
ACTION_REOPEN = "reopen"
ACTIONS = (
    ACTION_ACCEPT,
    ACTION_LATER,
    ACTION_DISMISS,
    ACTION_HELPED,
    ACTION_NOT_HELPED,
    ACTION_REOPEN,
)
#: Action -> (the statuses it may start from, the status it ends in).
_MOVES: dict[str, tuple[tuple[str, ...], str]] = {
    ACTION_ACCEPT: (WAITING, STATUS_ACCEPTED),
    ACTION_LATER: ((STATUS_OPEN,), STATUS_LATER),
    ACTION_DISMISS: (WAITING, STATUS_DISMISSED),
    ACTION_HELPED: ((STATUS_ACCEPTED,), STATUS_HELPED),
    ACTION_NOT_HELPED: ((STATUS_ACCEPTED,), STATUS_NOT_HELPED),
    # The message an Accept sends could not be sent: the record waits again.
    ACTION_REOPEN: ((STATUS_ACCEPTED,), STATUS_OPEN),
}

DISMISS_NOT_USEFUL = "not_useful"
DISMISS_ALREADY_DONE = "already_done"
DISMISS_WRONG = "wrong"
DISMISS_NOT_THIS_KIND = "not_this_kind"
DISMISS_REASONS = (DISMISS_NOT_USEFUL, DISMISS_ALREADY_DONE, DISMISS_WRONG, DISMISS_NOT_THIS_KIND)

TITLE_MAX = 120
WHY_MAX = 600
PROMPT_MAX = 2000
DONE_WHEN_MAX = 300
NOTE_MAX = 200
MIN_EVIDENCE = 2
MAX_EVIDENCE = 6
MAX_CANDIDATES = 5
MAX_KEPT_PER_ASK = 3
MAX_OPEN = 6
DAILY_KEPT_CAP = 6
MAX_RECORDS = 500

DAY = 24 * 3600
FRESH_EVIDENCE_SECS = 7 * DAY
LATER_SECS = 7 * DAY
OPEN_EXPIRES_SECS = 14 * DAY
ANSWERED_KEEP_SECS = 90 * DAY
DISMISSED_DEDUPE_SECS = 90 * DAY
DONE_DEDUPE_SECS = 30 * DAY
MUTE_AFTER = 3
MUTE_WINDOW_SECS = 30 * DAY
MUTE_SECS = 30 * DAY
#: How long an ask admits the tool after it opened; the next Heartbeat fire closes
#: it sooner.
ASK_WINDOW_SECS = 30 * 60
#: The least time between two asks of one Bot: at most six a day.
ASK_GAP_SECS = 4 * 3600
MAX_ASKS_KEPT = 200

#: Drop reasons, as counted on the ask.
DROP_SCHEMA = "schema"
DROP_NOT_HIGH = "not_high_confidence"
DROP_EVIDENCE = "evidence_unresolved"
DROP_STALE = "evidence_not_recent"
DROP_UNANCHORED = "not_anchored"
DROP_NO_LONGER_HOLDS = "evidence_no_longer_holds"
DROP_DUPLICATE = "duplicate"
DROP_MUTED = "kind_muted"
DROP_RANKED_OUT = "ranked_out"
DROP_FULL = "open_list_full"
DROP_DAILY_CAP = "daily_cap_reached"

_ID_RE = re.compile(r"^r[0-9a-f]{10}\Z")
_STOP_WORDS = frozenset(
    "a an and the to of for in on at by with from into is are be it this that".split()
)

_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}  # process-cache-ok: per-slug locks hold no record data


class RecommendationError(ValueError):
    """A request the store refuses, with a stable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RecommendationsUnreadable(OSError):
    """The stored list exists but cannot be parsed; nothing is written over it."""


def _now() -> float:
    return time.time()


def _lock_for(slug: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(slug, threading.Lock())


def is_recommendation_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def record_path(slug: str) -> Path:
    """``member-records/member-recommendations/<slug>.json``, containment-checked."""
    from kiro_crew.members import _member_record_path

    return _member_record_path(RECORDS_DIR_NAME, slug)


def _empty(member: str) -> dict[str, Any]:
    return {"member": member, "records": [], "asks": [], "muted": {}, "no_ask": 0}


def _read(slug: str, member: str, *, for_write: bool = False) -> dict[str, Any]:
    """The stored document, or an empty one. A file of another Bot reads as none."""
    path = record_path(slug)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return _empty(member)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        # Never read as empty: the next write would replace the owner's history.
        raise RecommendationsUnreadable(f"recommendations of {slug!r} are malformed") from None
    if not isinstance(data, dict):
        raise RecommendationsUnreadable(f"recommendations of {slug!r} are malformed")
    # Name-scoped like the goals: a colliding slug's file is another Bot's, and a
    # stable member id equal to the slug is this Bot whatever its name is now.
    if data.get("member_id") != slug and data.get("member") != member:
        if for_write:
            raise RecommendationsUnreadable(f"recommendations of {slug!r} belong to another Bot")
        return _empty(member)
    records = data.get("records")
    asks = data.get("asks")
    no_ask = data.get("no_ask")
    muted = data.get("muted")
    return {
        "member": member,
        "member_id": data.get("member_id") if isinstance(data.get("member_id"), str) else "",
        "records": [r for r in records if _valid_record(r)] if isinstance(records, list) else [],
        "asks": [a for a in asks if isinstance(a, dict)] if isinstance(asks, list) else [],
        "no_ask": no_ask if isinstance(no_ask, int) and not isinstance(no_ask, bool) else 0,
        "muted": (
            {k: float(v) for k, v in muted.items() if k in KINDS and isinstance(v, (int, float))}
            if isinstance(muted, dict)
            else {}
        ),
    }


def _valid_record(r: Any) -> bool:
    return (
        isinstance(r, dict)
        and is_recommendation_id(r.get("id"))
        and r.get("status") in STATUSES
        and isinstance(r.get("title"), str)
        and isinstance(r.get("prompt"), str)
    )


def _write(slug: str, doc: dict[str, Any]) -> None:
    from kiro_crew.members import _persist_member_record, _stable_member_slug

    member = doc["member"]
    doc["member_id"] = slug if _stable_member_slug(slug, member) else ""
    _persist_member_record(record_path(slug), doc)


def _tidy(doc: dict[str, Any], now: float) -> bool:
    """Apply the time rules in place; ``True`` when anything changed.

    An open record expires after 14 days, a ``later`` one waits again after 7,
    answered and expired records go after 90 days, and past :data:`MAX_RECORDS`
    the oldest answered ones go first.
    """
    changed = False
    keep: list[dict[str, Any]] = []
    for r in doc["records"]:
        status, at = r["status"], float(r.get("status_at") or r.get("created_at") or 0)
        if status == STATUS_LATER and now >= float(r.get("later_until") or 0):
            # Back to open at its return time, not at this read: its 14 days start
            # there, and a gateway that was down past them expires it in this pass.
            back = float(r.get("later_until") or now)
            r.update(status=STATUS_OPEN, status_at=back, open_since=back, later_until=None)
            status = STATUS_OPEN
            changed = True
        if status == STATUS_OPEN and now - _open_since(r) >= OPEN_EXPIRES_SECS:
            status, at = STATUS_EXPIRED, _open_since(r) + OPEN_EXPIRES_SECS
            r.update(status=status, status_at=at)
            changed = True
        if status not in WAITING and now - at >= ANSWERED_KEEP_SECS:
            changed = True
            continue
        keep.append(r)
    answered = [r for r in keep if r["status"] not in WAITING]
    over = len(keep) - MAX_RECORDS
    if over > 0:
        answered.sort(key=lambda r: float(r.get("status_at") or 0))
        gone = {id(r) for r in answered[:over]}
        keep = [r for r in keep if id(r) not in gone]
        changed = True
    doc["records"] = keep
    muted = {k: v for k, v in doc["muted"].items() if v > now}
    if muted != doc["muted"]:
        doc["muted"] = muted
        changed = True
    asks = [a for a in doc["asks"] if now - float(a.get("opened_at") or 0) < ANSWERED_KEEP_SECS]
    asks = asks[-MAX_ASKS_KEPT:]
    if asks:
        last = asks[-1]
        if (
            last.get("result") == "open"
            and now - float(last.get("opened_at") or 0) > ASK_WINDOW_SECS
        ):
            last["result"] = "none_proposed"
            changed = True
    if asks != doc["asks"]:
        doc["asks"] = asks
        changed = True
    return changed


def _open_since(r: dict[str, Any]) -> float:
    return float(r.get("open_since") or r.get("created_at") or 0)


def _mutate(slug: str, member: str, fn: Callable[[dict[str, Any], float], Any]) -> Any:
    with _lock_for(slug):
        now = _now()
        doc = _read(slug, member, for_write=True)
        changed = _tidy(doc, now)
        result, wrote = fn(doc, now)
        if wrote or changed:
            _write(slug, doc)
        return result


def read(slug: str, member: str) -> dict[str, Any]:
    """*member*'s recommendations as the owner reads them, with the time rules applied.

    Newest first. Only mutations persist the time rules. Blocking file IO.
    """
    with _lock_for(slug):
        now = _now()
        doc = _read(slug, member)
        _tidy(doc, now)
        records = sorted(doc["records"], key=lambda r: -float(r.get("created_at") or 0))
        return {
            "records": [_public(r) for r in records],
            "open": sum(1 for r in records if r["status"] == STATUS_OPEN),
            "muted": sorted(doc["muted"]),
            "last_ask": _public_ask(doc["asks"][-1]) if doc["asks"] else None,
            "kept_today": _kept_today(doc, now),
            "daily_cap": DAILY_KEPT_CAP,
        }


_PUBLIC_FIELDS = (
    "id",
    "created_at",
    "ask_id",
    "kind",
    "title",
    "why",
    "evidence",
    "prompt",
    "done_when",
    "effort",
    "goal_ref",
    "score",
    "status",
    "status_at",
    "status_by",
    "dismiss_reason",
    "dismiss_note",
    "later_until",
)


def _public(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r.get(k) for k in _PUBLIC_FIELDS}


def _public_ask(ask: dict[str, Any]) -> dict[str, Any]:
    return {
        k: ask.get(k) for k in ("ask_id", "opened_at", "proposed_at", "result", "kept", "dropped")
    }


# ── the ask ──


def _day_start(now: float) -> float:
    """The start of *now*'s day on this machine's clock.

    shortcut: the gateway's local day, not the owner's stored time zone; read the
    Bot's schedule time zone here if owners report the day turning at the wrong hour.
    """
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def _kept_today(doc: dict[str, Any], now: float) -> int:
    start = _day_start(now)
    return sum(1 for r in doc["records"] if float(r.get("created_at") or 0) >= start)


def _waiting(doc: dict[str, Any]) -> int:
    return sum(1 for r in doc["records"] if r["status"] in WAITING)


def _close_open_asks(doc: dict[str, Any]) -> None:
    for ask in doc["asks"]:
        if ask.get("result") == "open":
            ask["result"] = "none_proposed"


def open_ask(slug: str, member: str) -> str | None:
    """Open an ask for one Heartbeat wake and return its id, or ``None``. Blocking IO.

    The Heartbeat's hook calls this once per fire whose wake gate passed. It first
    closes an ask still open (``none_proposed``: the Bot did not call), then opens a
    new one only when the last ask is :data:`ASK_GAP_SECS` old, fewer than
    :data:`DAILY_KEPT_CAP` were kept today and fewer than :data:`MAX_OPEN` wait.
    The tool is admitted for :data:`ASK_WINDOW_SECS` after it, once.
    """

    def start(doc: dict[str, Any], now: float) -> tuple[str | None, bool]:
        _close_open_asks(doc)
        last = max((float(a.get("opened_at") or 0) for a in doc["asks"]), default=0.0)
        if (
            now - last < ASK_GAP_SECS
            or _kept_today(doc, now) >= DAILY_KEPT_CAP
            or _waiting(doc) >= MAX_OPEN
        ):
            return None, True
        ask_id = "a" + secrets.token_hex(5)
        doc["asks"].append({"ask_id": ask_id, "opened_at": now, "result": "open"})
        return ask_id, True

    return _mutate(slug, member, start)


# ── the candidate ──


def _text(raw: Any, *, max_chars: int, multiline: bool, what: str, required: bool = True) -> str:
    """*raw* cleaned as a goal's text is, then through the credential and
    exfiltration-URL scrubbers: the Bot wrote it, and the owner, a Shared Crew
    teammate and the bell read it."""
    from kiro_crew import member_goals

    if raw is None and not required:
        return ""
    try:
        text = member_goals.clean_text(raw, max_chars=max_chars, multiline=multiline, what=what)
    except member_goals.GoalError as exc:
        raise RecommendationError(DROP_SCHEMA, str(exc)) from None
    text = member_goals.scrub_text(text)
    if required and not text.strip():
        raise RecommendationError(DROP_SCHEMA, f"{what} is required")
    return text.strip()


def clean_candidate(raw: Any) -> dict[str, Any]:
    """One candidate as the tool passed it, cleaned; :class:`RecommendationError` if refused.

    C6 and C7 live here: a concrete prompt (1-2,000 characters), a "done when"
    line, and ``confidence: high``.
    """
    if not isinstance(raw, dict):
        raise RecommendationError(DROP_SCHEMA, "a candidate is an object")
    if raw.get("confidence") != "high":
        raise RecommendationError(DROP_NOT_HIGH, "only a high-confidence candidate is kept")
    kind, effort = raw.get("kind"), raw.get("effort", "medium")
    if kind not in KINDS:
        raise RecommendationError(DROP_SCHEMA, "kind must be one of " + ", ".join(KINDS))
    if effort not in EFFORTS:
        raise RecommendationError(DROP_SCHEMA, "effort must be one of " + ", ".join(EFFORTS))
    evidence_raw = raw.get("evidence")
    if not isinstance(evidence_raw, list) or len(evidence_raw) > MAX_EVIDENCE:
        raise RecommendationError(DROP_SCHEMA, f"evidence is a list of up to {MAX_EVIDENCE}")
    evidence: list[dict[str, str]] = []
    for e in evidence_raw:
        if (
            not isinstance(e, dict)
            or e.get("kind") not in EVIDENCE_KINDS
            or not isinstance(e.get("id"), str)
            or not 0 < len(e["id"]) <= 64
        ):
            raise RecommendationError(DROP_SCHEMA, "each evidence pointer is {kind, id}")
        pointer = {"kind": e["kind"], "id": e["id"]}
        if pointer not in evidence:
            evidence.append(pointer)
    goal_ref = raw.get("goal_ref")
    if goal_ref is not None and not (isinstance(goal_ref, str) and 0 < len(goal_ref) <= 64):
        raise RecommendationError(DROP_SCHEMA, "goal_ref is an id of up to 64 characters")
    return {
        "kind": kind,
        "effort": effort,
        "goal_ref": goal_ref,
        "title": _text(raw.get("title"), max_chars=TITLE_MAX, multiline=False, what="title"),
        "why": _text(raw.get("why"), max_chars=WHY_MAX, multiline=True, what="why"),
        "prompt": _text(raw.get("prompt"), max_chars=PROMPT_MAX, multiline=True, what="prompt"),
        "done_when": _text(
            raw.get("done_when"), max_chars=DONE_WHEN_MAX, multiline=False, what="done_when"
        ),
        "evidence": evidence,
    }


#: Resolves one evidence pointer to ``{kind, id, updated_at, holds}`` for this Bot,
#: or ``None`` when it is not a record this Bot owns.
Resolver = Callable[[Mapping[str, str]], "dict[str, Any] | None"]


def dedupe_key(candidate: Mapping[str, Any]) -> str:
    """The kind, the title's words without numbers or stop words, and the evidence ids."""
    words = re.findall(r"[^\W\d_]+", str(candidate.get("title") or "").lower())
    title = " ".join(w for w in words if w not in _STOP_WORDS)
    ids = ",".join(sorted(f"{e['kind']}:{e['id']}" for e in candidate.get("evidence") or []))
    return f"{candidate.get('kind')}|{title}|{ids}"


def check_candidate(
    candidate: dict[str, Any],
    resolve: Resolver,
    doc: Mapping[str, Any],
    *,
    now: float,
) -> tuple[str | None, list[dict[str, Any]], dict[str, Any] | None]:
    """``(drop_reason, resolved evidence, record to merge into)`` for a cleaned candidate.

    C1: at least :data:`MIN_EVIDENCE` pointers, each a record this Bot owns.
    C2: at least one touched in the last 7 days. C3: at least one is a goal or key
    result the owner set, or a work item of the Bot's own. C4: each still holds
    now (the key result is still behind its target, the work item still open).
    C5: no duplicate of a recent answer and its kind not muted; a duplicate of a
    waiting record is merged into that record instead of dropped.
    """
    evidence = candidate["evidence"]
    if len(evidence) < MIN_EVIDENCE:
        return DROP_EVIDENCE, [], None
    resolved: list[dict[str, Any]] = []
    for pointer in evidence:
        found = resolve(pointer)
        if found is None:
            return DROP_EVIDENCE, [], None
        resolved.append(found)
    if not any(now - float(e.get("updated_at") or 0) <= FRESH_EVIDENCE_SECS for e in resolved):
        return DROP_STALE, resolved, None
    if not any(e["kind"] in ANCHOR_KINDS for e in resolved):
        return DROP_UNANCHORED, resolved, None
    if not all(e.get("holds") for e in resolved):
        return DROP_NO_LONGER_HOLDS, resolved, None
    if float(doc["muted"].get(candidate["kind"]) or 0) > now:
        return DROP_MUTED, resolved, None
    key = dedupe_key(candidate)
    for r in doc["records"]:
        if r.get("dedupe_key") != key:
            continue
        age = now - float(r.get("status_at") or 0)
        if r["status"] in WAITING:
            return None, resolved, r
        if r["status"] == STATUS_DISMISSED and age < DISMISSED_DEDUPE_SECS:
            return DROP_DUPLICATE, resolved, None
        if r["status"] in (STATUS_ACCEPTED, STATUS_HELPED, STATUS_NOT_HELPED) and (
            age < DONE_DEDUPE_SECS
        ):
            return DROP_DUPLICATE, resolved, None
    return None, resolved, None


def _new_record(
    candidate: dict[str, Any], ask_id: str, score: float, now: float, taken: set[str]
) -> dict[str, Any]:
    rec_id = "r" + secrets.token_hex(5)
    while rec_id in taken:
        rec_id = "r" + secrets.token_hex(5)
    refs = [e["id"] for e in candidate["evidence"] if e["kind"] in ("goal", "key_result")]
    goal_ref = candidate.get("goal_ref")
    if goal_ref not in refs:
        goal_ref = refs[0] if refs else None
    return {
        "id": rec_id,
        "created_at": now,
        "ask_id": ask_id,
        "kind": candidate["kind"],
        "title": candidate["title"],
        "why": candidate["why"],
        "evidence": candidate["evidence"],
        "prompt": candidate["prompt"],
        "done_when": candidate["done_when"],
        "effort": candidate["effort"],
        "goal_ref": goal_ref,
        "score": score,
        "dedupe_key": dedupe_key(candidate),
        "status": STATUS_OPEN,
        "status_at": now,
        "status_by": None,
        "dismiss_reason": None,
        "dismiss_note": None,
        "later_until": None,
        "linked_session": None,
    }


def propose(
    slug: str,
    member: str,
    candidates: Any,
    resolve: Resolver,
) -> dict[str, Any]:
    """Check *candidates* from one ask and keep the best that pass.

    Returns ``{ask_id, kept: [record], merged: [id], dropped: {reason: n},
    results: [{index, outcome, reason?, id?}]}``: each candidate in order, ``kept``,
    ``merged`` into a waiting record, or ``dropped`` with the check it failed.
    Refused with ``no_ask`` outside an open ask (counted on the store) and
    ``ask_already_used`` for a second call in one ask. Blocking file IO; *resolve*
    is called under the Bot's store lock, so it must not write this store.
    """
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= MAX_CANDIDATES:
        raise RecommendationError(
            "invalid_candidates", f"candidates is a list of 1 to {MAX_CANDIDATES}"
        )

    def apply(doc: dict[str, Any], now: float) -> tuple[dict[str, Any], bool]:
        ask = doc["asks"][-1] if doc["asks"] else None
        if ask is None or ask.get("result") != "open":
            if (
                ask is not None
                and ask.get("proposed_at")
                and now - float(ask.get("opened_at") or 0) <= ASK_WINDOW_SECS
            ):
                return {"refused": "ask_already_used"}, False
            doc["no_ask"] = int(doc.get("no_ask") or 0) + 1
            return {"refused": "no_ask"}, True
        dropped: dict[str, int] = {}
        results: list[dict[str, Any]] = []
        passing: list[tuple[float, int, dict[str, Any]]] = []
        merged: list[str] = []

        def drop(index: int, reason: str) -> None:
            dropped[reason] = dropped.get(reason, 0) + 1
            results.append({"index": index, "outcome": "dropped", "reason": reason})

        for index, raw in enumerate(candidates):
            try:
                candidate = clean_candidate(raw)
            except RecommendationError as exc:
                drop(index, exc.code)
                continue
            reason, resolved, into = check_candidate(candidate, resolve, doc, now=now)
            if reason is not None:
                drop(index, reason)
                continue
            if into is not None:
                extra = [e for e in candidate["evidence"] if e not in into["evidence"]]
                into["evidence"] = (into["evidence"] + extra)[:MAX_EVIDENCE]
                merged.append(into["id"])
                results.append({"index": index, "outcome": "merged", "id": into["id"]})
                continue
            rank = recommendation_scoring.score(candidate, resolved, doc["records"], now=now)
            passing.append((rank, index, candidate))
        passing.sort(key=lambda p: -p[0])
        room, limit_reason = min(
            (MAX_KEPT_PER_ASK, DROP_RANKED_OUT),
            (MAX_OPEN - _waiting(doc), DROP_FULL),
            (DAILY_KEPT_CAP - _kept_today(doc, now), DROP_DAILY_CAP),
            key=lambda limit: limit[0],
        )
        kept: list[dict[str, Any]] = []
        seen: set[str] = set()
        taken = {r["id"] for r in doc["records"]}
        for rank, index, candidate in passing:
            key = dedupe_key(candidate)
            if key in seen:
                drop(index, DROP_DUPLICATE)
                continue
            if len(kept) >= room:
                drop(index, limit_reason)
                continue
            seen.add(key)
            rec = _new_record(candidate, ask["ask_id"], rank, now, taken)
            taken.add(rec["id"])
            kept.append(rec)
            results.append({"index": index, "outcome": "kept", "id": rec["id"]})
        doc["records"].extend(kept)
        ask.update(
            result="kept" if kept else "merged" if merged else "none_qualified",
            proposed_at=now,
            proposed=len(candidates),
            kept=len(kept),
            dropped=dropped,
        )
        results.sort(key=lambda r: r["index"])
        return (
            {
                "ask_id": ask["ask_id"],
                "kept": [_public(r) for r in kept],
                "merged": merged,
                "dropped": dropped,
                "results": results,
            },
            True,
        )

    result = _mutate(slug, member, apply)
    if "refused" in result:
        code = result["refused"]
        raise RecommendationError(
            code,
            (
                "this ask already has its call; nothing was saved"
                if code == "ask_already_used"
                else "no ask is open; nothing was saved"
            ),
        )
    return result


# ── the owner's actions ──


def act(
    slug: str,
    member: str,
    rec_id: Any,
    action: Any,
    *,
    by: str,
    reason: Any = None,
    note: Any = None,
    linked_session: Any = None,
) -> dict[str, Any]:
    """Move one record by the owner's *action*; the record as saved.

    A dismissal takes a reason from :data:`DISMISS_REASONS` and an optional note;
    three ``not_this_kind`` dismissals of one kind in 30 days mute that kind for
    30 days. :class:`RecommendationError` when the record is gone or the action
    does not apply to its status (``changed_meanwhile``: another tab answered it).
    """
    if not is_recommendation_id(rec_id):
        raise RecommendationError("invalid_id", "unknown recommendation id")
    if not isinstance(action, str) or action not in _MOVES:
        raise RecommendationError("invalid_action", "action must be one of " + ", ".join(ACTIONS))
    if action == ACTION_DISMISS and (not isinstance(reason, str) or reason not in DISMISS_REASONS):
        raise RecommendationError(
            "invalid_reason", "a dismissal names one of " + ", ".join(DISMISS_REASONS)
        )
    clean_note = ""
    if action == ACTION_DISMISS and note not in (None, ""):
        clean_note = _text(note, max_chars=NOTE_MAX, multiline=False, what="note", required=False)

    def move(doc: dict[str, Any], now: float) -> tuple[dict[str, Any], bool]:
        rec = next((r for r in doc["records"] if r["id"] == rec_id), None)
        if rec is None:
            raise RecommendationError("not_found", "no such recommendation")
        starts, ends = _MOVES[action]
        if rec["status"] not in starts:
            raise RecommendationError(
                "changed_meanwhile", f"this recommendation is already {rec['status']}"
            )
        rec.update(status=ends, status_at=now, status_by=by)
        if action == ACTION_LATER:
            rec["later_until"] = now + LATER_SECS
        elif action == ACTION_DISMISS:
            rec["dismiss_reason"], rec["dismiss_note"] = reason, clean_note or None
            if reason == DISMISS_NOT_THIS_KIND:
                recent = sum(
                    1
                    for r in doc["records"]
                    if r["kind"] == rec["kind"]
                    and r.get("dismiss_reason") == DISMISS_NOT_THIS_KIND
                    and now - float(r.get("status_at") or 0) <= MUTE_WINDOW_SECS
                )
                if recent >= MUTE_AFTER:
                    doc["muted"][rec["kind"]] = now + MUTE_SECS
        elif action == ACTION_ACCEPT:
            rec["later_until"] = None
            if isinstance(linked_session, str) and linked_session:
                rec["linked_session"] = linked_session[:200]
        elif action == ACTION_REOPEN:
            # Waiting again after a send that never left: its 14 days start over.
            rec["linked_session"] = None
            rec["open_since"] = now
        return _public(rec), True

    return _mutate(slug, member, move)


def kept_summary(kept: Sequence[Mapping[str, Any]]) -> str:
    """The bell's body for one ask that kept *kept*: the titles, one per line."""
    return "\n".join(str(r.get("title") or "") for r in kept)[:400]
