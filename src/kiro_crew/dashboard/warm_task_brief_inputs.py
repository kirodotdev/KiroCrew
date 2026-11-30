"""What the warm welcome reads besides what waits on the owner (that list is
``member_waiting.waiting_items``, the "Waiting on you" list): a bounded live read
of the pull requests the work items hold, the open work items, the ledger digest
and the owner's language.

Each live read carries the time it was made, so the welcome says "not read since
HH:MM" instead of repeating a stale state as current.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from kiro_crew.history_schema import transcript_sort_key
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.session_summary import TranscriptTurn

logger = logging.getLogger(__name__)

# The open-items list's budget, in characters of each entry's compact JSON: it
# keeps whole entries, most important first, until the next would not fit.
OPEN_ITEMS_CHARS = 9_000
_ITEM_TEXT_CHARS = 400
# The live read: at most this many pull requests, each answer reused for 15
# minutes (the repo's GitHub polling rule).
MAX_LIVE_PRS = 5
LIVE_PR_TTL_SECS = 15 * 60
# Total time one welcome may spend inside live reads, every attempt included.
# A read still running at the limit is abandoned and its PRs are "not checked".
LIVE_READ_TOTAL_SECS = 10.0
_MAX_LIVE_CACHE = 256
CHECKS_NOT_READ = "not fully read"
_RECENT_OWNER_TURNS = 3
_OWNER_SAMPLE_CHARS = 300

# ASCII boundaries: a CJK letter next to a number is a boundary, as a space is.
# A number ends at a non-word character: ``#007bff`` is a colour, not PR 7.
# A number just before a field cap's closing ``…`` was cut by the gateway
# (a five-digit number capped to four digits and ``…``) and names no PR.
_PR_END = r"(?![0-9A-Za-z_])(?!…$)"
_PR_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})/pull/(\d{1,9})" + _PR_END,
    re.ASCII | re.M,
)
_REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


def parse_epoch(raw: object) -> float | None:
    """Epoch of an ISO-8601 stamp; a naive one reads as UTC."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        value = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def clock(epoch: float | None) -> str:
    """``HH:MM`` in the owner's configured time zone (with the date when it is
    not today), or "" for no time."""
    if epoch is None:
        return ""
    try:
        # Deferred: the cron package imports the gateway's config stack, which
        # this module (loaded with the dashboard) must not pull in at import.
        from kiro_crew.cron_service.schedule import get_local_tz

        zone = get_local_tz()[1]
    except Exception:
        zone = timezone.utc
    try:
        when = datetime.fromtimestamp(epoch, zone)
    except (OverflowError, ValueError, OSError):
        # A stamp out of the platform's range (an agent-written year 1, say) has
        # no clock reading: "" is "no time", never a raised error.
        return ""
    # Another day gets its date, so "since 14:05" never reads as today.
    same_day = when.date() == datetime.now(zone).date()
    return when.strftime("%H:%M" if same_day else "%Y-%m-%d %H:%M")


def _ends(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    half = max(1, (cap - 40) // 2)
    return f"{text[:half]}\n[... {len(text) - 2 * half} characters omitted ...]\n{text[-half:]}"


def _size(entry: object) -> int:
    return len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))


def fit(entries: Iterable[dict[str, Any]], budget: int) -> list[dict[str, Any]]:
    """The leading *entries* whose compact JSON fits *budget*, whole."""
    kept: list[dict[str, Any]] = []
    used = 0
    for entry in entries:
        size = _size(entry)
        if used + size > budget:
            break
        kept.append(entry)
        used += size
    return kept


def row_epoch(raw: object) -> float | None:
    """Epoch of a transcript row's ``ts``; older builds wrote naive local time."""
    if not isinstance(raw, str) or not raw:
        return None
    bucket, epoch = transcript_sort_key(raw)
    return epoch if bucket == 0 else None


# ---------------------------------------------------------------- items


def _item_epochs(item: Mapping[str, Any]) -> list[float]:
    return [
        epoch
        for key in ("last_report_at", "decided_at", "closed_at")
        if (epoch := parse_epoch(item.get(key))) is not None
    ]


def changed_since(item: Mapping[str, Any], anchor: float | None) -> bool:
    """Whether a worker report, a decision or a close landed after *anchor*."""
    return anchor is not None and any(epoch > anchor for epoch in _item_epochs(item))


def is_open_ask(item: Mapping[str, Any], terminal: Callable[[object], bool]) -> bool:
    return not terminal(item.get("state")) and item.get("status") in ("question", "blocked")


def _item_entry(item: Mapping[str, Any], anchor: float | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "item_id": item.get("item_id"),
        "title": item.get("title"),
        "state": item.get("state"),
        "status": item.get("status"),
    }
    if item.get("reason"):
        entry["reason"] = item["reason"]
    # Spelled "#N", the form the brief writes and the PR-number post-check reads.
    if isinstance(item.get("pr"), int) and item["pr"] > 0:
        entry["pr"] = f"#{item['pr']}"
    for key in ("summary", "decision"):
        value = item.get(key)
        if isinstance(value, str) and value:
            entry[key] = _ends(value, _ITEM_TEXT_CHARS)
    reported = parse_epoch(item.get("last_report_at"))
    if reported is not None:
        entry["worker_report_at"] = clock(reported)
    if changed_since(item, anchor):
        entry["changed_since_away"] = True
    return entry


def open_item_entries(
    items: Sequence[Mapping[str, Any]],
    anchor: float | None,
    terminal: Callable[[object], bool],
) -> list[dict[str, Any]]:
    """Open items, and terminal ones that closed while the owner was away.

    Questions and blocked items first, then the ones that changed, then the
    rest by their newest report.
    """
    chosen = [
        item for item in items if not terminal(item.get("state")) or changed_since(item, anchor)
    ]

    def rank(item: Mapping[str, Any]) -> tuple[int, int, float]:
        epochs = _item_epochs(item)
        return (
            0 if is_open_ask(item, terminal) else 1,
            0 if changed_since(item, anchor) else 1,
            -max(epochs, default=0.0),
        )

    return fit((_item_entry(item, anchor) for item in sorted(chosen, key=rank)), OPEN_ITEMS_CHARS)


# Fields a ledger READ derives from the clock or from other fields. They are
# never part of a stored record, but a record passed through a read could
# carry them, and idle time alone must not count as a change.
_DIGEST_EXCLUDED = frozenset(
    {
        "stale",
        "orphaned",
        "unpatrolled",
        "pending_overdue",
        "report_undelivered",
        "acceptance_concrete",
        "read_at",
    }
)


def _stored(record: object) -> Any:
    """*record* as stored: a ledger record's own ``to_dict``, a mapping as is,
    with the derived fields dropped."""
    to_dict = getattr(record, "to_dict", None)
    raw = to_dict() if callable(to_dict) else record
    if isinstance(raw, Mapping):
        return {k: v for k, v in raw.items() if k not in _DIGEST_EXCLUDED}
    return raw


def ledger_digest(
    conductor: object,
    items: Sequence[object],
    session_state: Mapping[str, Any],
    event_heads: Mapping[str, str] | None = None,
) -> str:
    """A digest of everything the work ledger and session ledger have stored.

    The whole conductor record, every item record and the session ledger are
    hashed as stored, minus only ``_DIGEST_EXCLUDED``, so any write changes it
    (a new stored field counts by default) and time passing alone does not.
    *event_heads* is each open item's newest event id: a write that appends an
    event and moves no item field (a person's steer) changes it too.
    """
    import hashlib

    stored_items = sorted(
        (_stored(item) for item in items),
        key=lambda row: str(row.get("item_id") if isinstance(row, Mapping) else row),
    )
    source = {
        "conductor": _stored(conductor) if conductor is not None else None,
        "items": stored_items,
        "session": _stored(session_state),
        "events": dict(event_heads or {}),
    }
    blob = json.dumps(
        source, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- transcript


def assistant_spoke_since(turns: Sequence[TranscriptTurn], anchor: float | None) -> bool:
    """Whether the thread said anything visible after *anchor*."""
    if anchor is None:
        return False
    for turn in turns:
        epoch = row_epoch(turn.ts)
        if (
            turn.role == "assistant"
            and epoch is not None
            and epoch > anchor
            and turn.text.strip("\u200b \t\r\n")
        ):
            return True
    return False


def owner_samples(turns: Sequence[TranscriptTurn]) -> list[str]:
    """The owner's last three genuine messages, for the reply language."""
    genuine = [t.text for t in turns if t.role == "user" and not t.injected and t.text.strip()]
    return [text[:_OWNER_SAMPLE_CHARS] for text in genuine[-_RECENT_OWNER_TURNS:]]


# ---------------------------------------------------------------- live PRs


@dataclass(frozen=True)
class PrRef:
    repo: str
    number: int

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}/pull/{self.number}"


def ledger_ref(item: Mapping[str, Any]) -> PrRef | None:
    """The pull request a work item holds in ledger data: its ``pr`` (or its
    acceptance's ``pr``) in its acceptance's ``repo``. ``None`` without both. The
    welcome and the conductor mode Board (``pr_facts``) both call this."""
    acceptance = item.get("acceptance")
    if not isinstance(acceptance, Mapping):
        return None
    repo = acceptance.get("repo")
    number = item.get("pr") if isinstance(item.get("pr"), int) else acceptance.get("pr")
    if not (isinstance(repo, str) and _REPO_RE.match(repo)):
        return None
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return None
    return PrRef(repo, number)


def pr_refs(
    texts: Iterable[str], ledger: Iterable[PrRef] = (), limit: int = MAX_LIVE_PRS
) -> list[PrRef]:
    """The pull requests to read live: the *ledger* refs, then every full PR
    URL in *texts*, in order, without repeats, at most *limit*. A PR's repo
    comes only from ledger data or the URL itself: a bare ``#N`` in text is
    never resolved to a repo."""
    refs: list[PrRef] = []
    found = [
        *ledger,
        *(
            PrRef(f"{m.group(1)}/{m.group(2)}", int(m.group(3)))
            for text in texts
            for m in _PR_URL_RE.finditer(text)
        ),
    ]
    for ref in found:
        if ref not in refs:
            refs.append(ref)
        if len(refs) >= limit:
            break
    return refs


def facts_of(response: object) -> dict[str, Any] | None:
    """One probe result's ``response`` reduced to what the brief states, or
    ``None`` for an error result (it carries no response)."""
    # Deferred: the monitoring stack is only needed once a brief reads a PR.
    from kiro_crew.monitoring.github_pull_request import GitHubPullRequestResponse
    from kiro_crew.monitoring.pull_request import PullRequestFacts

    # The GitHub provider hands back its own response type; the shared facts
    # type carries the same fields, so either is read the same way.
    if not isinstance(response, (GitHubPullRequestResponse, PullRequestFacts)):
        return None
    checks = {"failed": 0, "pending": 0, "passed": 0, "unknown": 0}
    for check in response.checks:
        if check.state in checks:
            checks[check.state] += 1
    # A check read that did not finish says nothing about green or red.
    complete = bool(getattr(response, "checks_complete", True))
    # A closed or merged PR's checks are not reported; an open one whose check
    # read did not finish says so in words, which survive the None-dropping in
    # read_live_prs.
    reported: dict[str, int] | str | None
    if response.state != "open":
        reported = None
    elif complete:
        reported = checks
    else:
        reported = CHECKS_NOT_READ
    return {
        "state": "draft" if response.state == "open" and response.draft else response.state,
        "review": response.review_decision or "",
        "mergeable": response.mergeability or "",
        "checks": reported,
    }


def _probe_github(urls: list[str]) -> dict[str, dict[str, Any] | None]:
    """Read each PR's state through the structured monitor's GitHub probe."""
    from kiro_crew.monitoring.github_pull_request import GitHubPullRequestProvider

    results = GitHubPullRequestProvider().probe(urls)
    return {url: facts_of(getattr(results.get(url), "response", None)) for url in urls}


# Module seam: tests replace it, so no unit test ever runs gh.
probe_github: Callable[[list[str]], dict[str, dict[str, Any] | None]] = _probe_github
# url -> (read epoch, facts). Shared by every thread in this process.
_live_cache: dict[str, tuple[float, dict[str, Any]]] = {}


async def read_live_prs(
    refs: Sequence[PrRef],
    now: float | None = None,
    budget: float = LIVE_READ_TOTAL_SECS,
    unit: str = "",
) -> list[dict[str, Any]]:
    """One entry per ref: its live state and read time, or ``checked: false``
    with the time of the last good read. The GitHub read gets *budget*
    seconds; past it every PR it was reading is not checked. With *unit* (the
    thread's crew log unit), each good read is also recorded there
    (:func:`_observe`). Never raises."""
    now = time.time() if now is None else now
    stale = [
        ref.url
        for ref in refs
        if ref.url not in _live_cache or now - _live_cache[ref.url][0] >= LIVE_PR_TTL_SECS
    ]
    if stale:
        try:
            if budget <= 0:
                raise TimeoutError
            fresh = await asyncio.wait_for(asyncio.to_thread(probe_github, stale), budget)
        except TimeoutError:
            logger.info("warm task brief live PR read hit its %.1fs limit", budget)
            fresh = {}
        except Exception:
            logger.debug("warm task brief live PR read failed", exc_info=True)
            fresh = {}
        for url, facts in fresh.items():
            if isinstance(facts, dict):
                _live_cache.pop(url, None)
                _live_cache[url] = (now, facts)
        while len(_live_cache) > _MAX_LIVE_CACHE:
            _live_cache.pop(next(iter(_live_cache)))
        failed = {url for url in stale if not isinstance(fresh.get(url), dict)}
    else:
        failed = set()
    entries: list[dict[str, Any]] = []
    for ref in refs:
        cached = _live_cache.get(ref.url)
        entry: dict[str, Any] = {"pr": f"#{ref.number}", "repo": ref.repo, "url": ref.url}
        if cached is None or ref.url in failed:
            entry["checked"] = False
            entry["not_checked_since"] = clock(cached[0]) if cached else "never"
        else:
            entry.update(cached[1])
            entry["checked"] = True
            entry["source"] = "GitHub"
            entry["read_at"] = clock(cached[0])
            entry["_read_epoch"] = cached[0]
        entries.append({k: v for k, v in entry.items() if v is not None})
    if unit:
        await _observe(unit, entries)
    return entries


# (unit, url, read epoch) whose append committed, so a cached read is written once
# per unit. A read is marked only once its append commits: one the writer refused or
# dropped is written again by the next read that sees it.
_observed: dict[tuple[str, str, float], None] = {}
# Queued and not yet settled, so a concurrent read does not queue it twice.
_observing: set[tuple[str, str, float]] = set()


async def _observe(unit: str, entries: Sequence[Mapping[str, Any]]) -> None:
    """Record each good read in *entries* as ``object/observed`` (producer
    ``warm_brief``) in crew log *unit*, once per read, so the ``objects`` slot fold
    serves it to the Board with its read time. No extra GitHub call. Never raises."""
    import hashlib

    fresh: list[tuple[str, dict[str, Any], float]] = []
    for entry in entries:
        epoch, url = entry.get("_read_epoch"), entry.get("url")
        if entry.get("checked") is not True or not isinstance(epoch, float) or not url:
            continue
        key = (unit, str(url), epoch)
        if key in _observed or key in _observing:
            continue
        _observing.add(key)
        facts = {k: entry[k] for k in ("state", "review", "mergeable", "checks") if k in entry}
        fresh.append((str(url), facts, epoch))
    if not fresh:
        return

    def settled(key: tuple[str, str, float]) -> Callable[[bool], None]:
        # Runs on the writer's thread; each step is one atomic container operation.
        def done(wrote: bool) -> None:
            if wrote:
                _observed[key] = None
                while len(_observed) > _MAX_LIVE_CACHE * 4:
                    _observed.pop(next(iter(_observed)), None)
            _observing.discard(key)

        return done

    def write() -> None:
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log.entry_types import OBJECT_PRODUCER_WARM_BRIEF

        for url, facts, epoch in fresh:
            done = settled((unit, url, epoch))
            try:
                blob = json.dumps(facts, sort_keys=True, default=str).encode("utf-8")
                crew_log_emit.on_object_observed(
                    unit,
                    producer=OBJECT_PRODUCER_WARM_BRIEF,
                    kind="github_pull_request",
                    target=url,
                    fingerprint=hashlib.sha256(blob).hexdigest()[:16],
                    facts=facts,
                    observed_at=epoch,
                    on_settled=done,
                )
            except Exception:
                done(False)
                raise

    try:
        await asyncio.to_thread(write)
    except Exception:
        logger.debug("warm task brief could not record its PR reads", exc_info=True)
        # A read the loop never reached was not queued: free it for the next read.
        for url, _facts, epoch in fresh:
            if (unit, url, epoch) not in _observed:
                _observing.discard((unit, url, epoch))


# The fixed-line languages: every table of the brief's own words has these rows.
BRIEF_LANGUAGES = frozenset({"en", "zh", "ja", "ko", "ru", "uk", "hi", "bn"})
# A ``dashboard.preferred_language`` code whose brief row has another name.
_PREFERRED_ROW = {"zh-CN": "zh"}
# The Russian alphabet; Cyrillic text with any other letter is not Russian.
_RUSSIAN = frozenset("абвгдеёжзийклмнопрстуфхцчшщъыьэюя")
_RUSSIAN_ONLY = frozenset("ёъыэ")
# Russian needs one letter of each set: Ukrainian and Bulgarian lack the first
# (Bulgarian writes ``ъ`` as a vowel), Belarusian lacks the second.
_RUSSIAN_MARKS = frozenset("ёыэ")
_NOT_BELARUSIAN = frozenset("иъщ")
_UKRAINIAN_ONLY = frozenset("ґєії")


def _cyrillic_language(letters: str) -> str:
    """``ru`` for Russian letters with one of ``ё ы э`` and one of ``и ъ щ``, ``uk`` for Ukrainian
    ones with no letter Ukrainian lacks, and English for any other Cyrillic
    (Belarusian ``ў``, Serbian ``ј``, Kazakh ``қ``, or shared letters alone such
    as "Що нового?"), never another language's Russian."""
    found = set(letters.lower())
    if found <= _RUSSIAN and found & _RUSSIAN_MARKS and found & _NOT_BELARUSIAN:
        return "ru"
    if found <= (_RUSSIAN - _RUSSIAN_ONLY) | _UKRAINIAN_ONLY and found & _UKRAINIAN_ONLY:
        return "uk"
    return "en"


def language_of(text: str, preferred: object = "") -> str:
    """The fixed-line language: the owner's configured *preferred* language
    (``dashboard.preferred_language``) when it has a row, else *text*'s script.
    A preference without a row reads as English."""
    if isinstance(preferred, str) and preferred:
        row = _PREFERRED_ROW.get(preferred, preferred)
        return row if row in BRIEF_LANGUAGES else "en"
    counts = {"zh": 0, "ja": 0, "ko": 0, "ru": 0, "hi": 0, "bn": 0}
    cyrillic: list[str] = []
    for char in text:
        point = ord(char)
        if 0x3040 <= point <= 0x30FF:
            counts["ja"] += 1
        elif 0x4E00 <= point <= 0x9FFF or 0x3400 <= point <= 0x4DBF:
            counts["zh"] += 1
        elif 0xAC00 <= point <= 0xD7AF or 0x1100 <= point <= 0x11FF:
            counts["ko"] += 1
        elif 0x0400 <= point <= 0x04FF:
            counts["ru"] += 1
            cyrillic.append(char)
        elif 0x0900 <= point <= 0x097F:
            counts["hi"] += 1
        elif 0x0980 <= point <= 0x09FF:
            counts["bn"] += 1
    # Kana marks Japanese even beside more Han characters.
    if counts["ja"]:
        return "ja"
    best = max(counts, key=lambda lang: counts[lang])
    if not counts[best]:
        return "en"
    # The Cyrillic count stands for every Cyrillic-script language.
    return _cyrillic_language("".join(cyrillic)) if best == "ru" else best


def redact(text: str) -> str:
    """*text* with exfiltration URLs and credentials redacted, as every posted field is."""
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text
