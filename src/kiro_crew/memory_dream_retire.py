"""Dreaming's ``retire_unused`` kind: experiences no chat has used for a while.

:mod:`kiro_crew.memory_dream` lists the proposals; this module decides, by code and
with no model call, which experiences qualify. An experience is an ``on_topic``
lesson or a legacy bare-string one, neither L1 nor L2, created and last edited at
least :data:`RETIRE_IDLE_DAYS` days ago, that no injection receipt of its store named
over those days (:func:`read_usage`): in no lesson, experience or per-turn block, no
``memory_recall`` result and no ``learn_add`` re-teach. Rows are held, and counted
by reason, when:

* the rule forbids or guards an action (:func:`is_safety_rule`): such a rule is
  quiet by design, so a lack of use says nothing (``safety_rule``);
* the receipts cannot show non-use for the whole span (``no_coverage``): they do not
  reach back that far, a shard cannot be read, the sample caps dropped an outcome
  line, an outcome line hit the id cap, Dreaming has not been on without a break
  for the whole span (:func:`observed_since`; outcome lines are written only while
  a memory stage is on), or a turn served the store lessons without a receipt in
  that span -- a channel, cron, heartbeat, hook or incognito chat
  (:func:`~kiro_crew.injection_receipts.unreceipted_at`);
* it was created or edited inside the span (``young``) or a receipt named it
  (``used``);
* the run already has :data:`RETIRE_PER_RUN` of them (``run_cap``).

Reads only; nothing here writes a memory row.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final

from kiro_crew import memory_kind_routing as _kind_log
from kiro_crew.lesson_validation import LESSON_APPLIES_ON_TOPIC, authored_lesson_applies
from kiro_crew.memory_dream import KIND_RETIRE, OBSERVING_FILE, Proposal, Row, Snapshot

#: ``retire_unused``: a lesson created and last edited at least this many days ago,
#: that no injection receipt of its store named in a block, a recall or a re-teach
#: over the same many days, and that the receipts cover for the whole span.
RETIRE_IDLE_DAYS: Final = 30
#: At most this many ``retire_unused`` proposals a run, well under
#: :data:`PROPOSALS_CAP`: they share the starting watermark, so a list they filled
#: alone would stop the run ``list_full`` before any batch kind is listed.
RETIRE_PER_RUN: Final = 100
#: Why a lesson that looked unused was not proposed for retirement, counted per run.
HOLD_SAFETY: Final = "safety_rule"
HOLD_USED: Final = "used"
HOLD_YOUNG: Final = "young"
HOLD_NO_COVERAGE: Final = "no_coverage"
#: An unused experience past :data:`RETIRE_PER_RUN`; a later run proposes it.
HOLD_RUN_CAP: Final = "run_cap"
#: A rule that forbids or guards an action. Such a rule is quiet by design: it
#: matters on the rare turn that would break it, so a lack of use says nothing.
_SAFETY_RULE_RE: Final = re.compile(
    r"\b(never|do not|don't|must|mustn't|refuse|forbid\w*|avoid\w*|only after|wait for|"
    r"without (asking|approval|confirm\w*|permission|consent)|"
    r"(ask|confirm|approval) (first|before)|before (any |every |the )?"
    r"(push\w*|merg\w*|delet\w*|kill\w*|deploy\w*|remov\w*|overwrit\w*))\b",
    re.IGNORECASE,
)
#: Words that name a dangerous action or secret anywhere in the rule or its NOT-clause.
_DANGER_RE: Final = re.compile(
    r"(force[- ]push|--force|rm -rf|git reset --hard|\bgit push\b|\bdrop (table|database)\b|"
    r"\bdestructive\b|\birreversible\b|\bcredential|\bsecret|\bpassword|\btoken\b|"
    r"\bproduction\b|\bpush guard\b|\bguard\b|\bsandbox\b|\bsecurity\b|\bexfiltrat|"
    r"\bauth\w*|\bpermission|\bowner gate\b)",
    re.IGNORECASE,
)
#: Typographic apostrophes, which models and smart-quote editors write, read as the
#: straight one, so "Don\u2019t" is the word :data:`_SAFETY_RULE_RE` names as "Don't".
_APOSTROPHES: Final = str.maketrans(dict.fromkeys("\u2018\u2019\u02bc", "'"))


def is_safety_rule(value: object) -> bool:
    """Whether lesson *value* forbids or guards an action (:data:`_SAFETY_RULE_RE`,
    :data:`_DANGER_RE`). Such a rule is never proposed for retirement on non-use."""
    rule = value if isinstance(value, str) else ""
    clause = ""
    if isinstance(value, dict):
        rule = str(value.get("rule") or "")
        clause = str(value.get("negative") or "")
    # Older consolidation wrote some rules as one snake_case token.
    rule, clause = rule.replace("_", " "), clause.replace("_", " ")
    rule = rule.translate(_APOSTROPHES)
    return bool(_SAFETY_RULE_RE.search(rule) or _DANGER_RE.search(f"{rule}\n{clause}"))


def is_experience(row: Row) -> bool:
    """An on-topic lesson (an experience), or a legacy bare-string one.

    A mapping with no ``applies`` is not one: readers serve it as a standing rule,
    and member consolidation still writes that shape for the rules it keeps.
    """
    if not row.is_lesson:
        return False
    if isinstance(row.value, str):
        return True
    return (
        isinstance(row.value, dict)
        and authored_lesson_applies(row.value.get("applies")) == LESSON_APPLIES_ON_TOPIC
    )


@dataclass(frozen=True)
class Usage:
    """What a store's injection receipts say about lesson use, ids only.

    *covered* is whether the receipts reach back :data:`RETIRE_IDLE_DAYS`, every
    shard in that span read, no recall or re-teach line in it was dropped by
    the sample caps (:func:`_outcomes_dropped`), none of this store's outcome
    lines in the span reached the per-line id cap, and no turn served this store
    lessons without a receipt in the span; *used*
    holds every key a line of the store named since then: in a lesson, experience
    or per-turn block, in a ``memory_recall`` result, or as a lesson a ``learn_add``
    re-taught.
    """

    covered: bool
    used: frozenset[str]


#: The receipt fields that name a lesson the agent was given or asked for.
_USED_BLOCKS: Final = ("lessons", "findings", "turn_lessons")
_USED_OUTCOMES: Final = ("recall", "learn_add")


def read_usage(receipt_dir: Path, store: str, now: datetime) -> Usage:
    """The :class:`Usage` of *store* from the receipt shards in *receipt_dir*. Never raises.

    Reads only the shards of the last :data:`RETIRE_IDLE_DAYS` days (named by local
    day, so one more day is read and each line is filtered on its own ``ts``).
    A recall or re-teach of this store at the per-line id cap may omit a use,
    so it makes coverage incomplete for the span, and so does an unreceipted
    stamp of this store from inside it, or an unreadable stamp file.
    """
    from kiro_crew.memory_shadow_trace import OUTCOME_IDS_CAP

    cutoff = now - timedelta(days=RETIRE_IDLE_DAYS)
    floor = (cutoff.date() - timedelta(days=1)).isoformat()
    try:
        names = sorted(p.name for p in receipt_dir.glob("*.jsonl"))
    except OSError:
        return Usage(False, frozenset())
    # A shard from before the cutoff means the receipts were being written then.
    covered = bool(names) and names[0][:10] <= cutoff.date().isoformat()
    used: set[str] = set()
    # Outcome lines of every store, per UTC day and kind, to compare with the
    # stage log's counters: a line the sample caps dropped was counted, not written.
    written: dict[tuple[str, str], int] = {}
    for name in names:
        if name[:10] < floor:
            continue
        try:
            text = (receipt_dir / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            # A shard that cannot be read may hold a use.
            covered = False
            continue
        for raw in text.splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(line, dict):
                continue
            at = _kind_log._parse_instant(str(line.get("ts") or "").replace("Z", "+00:00"))
            if at is None:
                continue
            phase = line.get("phase")
            if phase in _USED_OUTCOMES and isinstance(line.get(phase), dict):
                day = at.astimezone(timezone.utc).date().isoformat()
                written[(day, str(phase))] = written.get((day, str(phase)), 0) + 1
            if at < cutoff or (line.get("memory_store") or "default") != store:
                continue
            for field_name in _USED_BLOCKS:
                used.update(_str_keys(line.get(field_name)))
            for field_name in _USED_OUTCOMES:
                outcome = line.get(field_name)
                if isinstance(outcome, dict):
                    ids = outcome.get("ids")
                    if isinstance(ids, list) and len(ids) >= OUTCOME_IDS_CAP:
                        covered = False
                    used.update(_str_keys(ids))
    if covered and _outcomes_dropped(receipt_dir, cutoff, written):
        covered = False
    if covered and _unreceipted_since(receipt_dir, store, cutoff):
        covered = False
    return Usage(covered, frozenset(used))


def _unreceipted_since(receipt_dir: Path, store: str, cutoff: datetime) -> bool:
    """Whether a turn served *store* lessons without a receipt at or after *cutoff*;
    an unreadable stamp file counts as one."""
    from kiro_crew.injection_receipts import unreceipted_at

    try:
        stamp = unreceipted_at(receipt_dir, store)
    except (OSError, ValueError):
        return True
    return stamp is not None and stamp >= cutoff


def _str_keys(raw: object) -> list[str]:
    return [k for k in raw if isinstance(k, str)] if isinstance(raw, list) else []


def _outcomes_dropped(
    receipt_dir: Path, cutoff: datetime, written: Mapping[tuple[str, str], int]
) -> bool:
    """Whether the receipts' stage log counted more outcome lines on a day since
    *cutoff* than the shards hold: the sample caps dropped some, so a use may be
    missing. An unreadable stage log counts as dropped."""
    try:
        state = json.loads((receipt_dir / "stage-log.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    counts = state.get("counts") if isinstance(state, dict) else None
    if not isinstance(counts, dict):
        return False
    first = cutoff.date().isoformat()
    for day, kinds in counts.items():
        if not isinstance(day, str) or day < first or not isinstance(kinds, dict):
            continue
        for kind in _USED_OUTCOMES:
            modes = kinds.get(kind)
            for tally in modes.values() if isinstance(modes, dict) else ():
                lines = tally.get("lines") if isinstance(tally, dict) else None
                if isinstance(lines, int) and lines > written.get((day, kind), 0):
                    return True
    return False


def observed_since(directory: Path) -> datetime | None:
    """The instant in *directory*'s :data:`~kiro_crew.memory_dream.OBSERVING_FILE`
    since which Dreaming has been on without a break; ``None`` when it is missing or
    unreadable."""
    try:
        text = (directory / OBSERVING_FILE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _kind_log._parse_instant(text.strip())


def retire_hold(row: Row, usage: Usage, now: datetime) -> str | None:
    """Why unprotected experience *row* is not proposed for retirement, or ``None``.

    Checked in order: the receipts do not cover the span (``no_coverage``); the row
    was created or edited inside it (``young``); a receipt named it (``used``); it is
    a safety rule (``safety_rule``, :func:`is_safety_rule`).
    """
    if not usage.covered:
        return HOLD_NO_COVERAGE
    cutoff = now - timedelta(days=RETIRE_IDLE_DAYS)
    for stamp in (row.created_at, row.updated_at):
        instant = _kind_log._parse_instant(stamp)
        if instant is None or instant > cutoff:
            return HOLD_YOUNG
    if row.key in usage.used:
        return HOLD_USED
    if is_safety_rule(row.value):
        return HOLD_SAFETY
    return None


def retire_candidates(
    snap: Snapshot, claimed: set[str], usage: Usage, now: datetime
) -> tuple[list[Proposal], dict[str, int]]:
    """A ``retire_unused`` proposal for each unclaimed, unprotected servable experience
    :func:`retire_hold` lets through, in pool order and at most
    :data:`RETIRE_PER_RUN` of them, and the held ones counted by reason (the ones
    past the cap as :data:`HOLD_RUN_CAP`).

    Reads the whole servable pool, like :func:`mislabeled_candidates`: whether a
    row is in use changes with time, not with an edit the watermark would see.
    """
    proposals: list[Proposal] = []
    held: dict[str, int] = {}
    for row in snap.pool:
        if row.key in claimed or row.protected or not is_experience(row):
            continue
        reason = retire_hold(row, usage, now)
        if reason is not None:
            held[reason] = held.get(reason, 0) + 1
            continue
        if len(proposals) >= RETIRE_PER_RUN:
            held[HOLD_RUN_CAP] = held.get(HOLD_RUN_CAP, 0) + 1
            continue
        proposals.append(Proposal(KIND_RETIRE, [row.key], [row.key]))
        claimed.add(row.key)
    return proposals, held


def store_usage(usage: Callable[[datetime], Usage], now: datetime, data_home: Path | None) -> Usage:
    """*usage* at *now*, marked not covered when Dreaming has not been on without a
    break since :data:`RETIRE_IDLE_DAYS` ago (:func:`observed_since` of
    *data_home*; ``None`` reads as not)."""
    found = usage(now)
    start = observed_since(data_home) if data_home is not None else None
    cutoff = now - timedelta(days=RETIRE_IDLE_DAYS)
    if found.covered and (start is None or start > cutoff):
        return Usage(False, found.used)
    return found
