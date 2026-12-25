"""Feature Tips — memory-personalized feature discovery with weighted-random selection.

Uses a cadence-gate + glow + snooze model.
Selection uses weighted-random newer-biased pick (recency_decay ** rank).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew import tips_context, tips_rotation
from kiro_crew.agent_sdk.user_rate_limit_pause import user_rate_limit_pauses_background
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.background_failure_log import log_background_failure
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.context import ContextBuilder, ui_language_tag
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE
from kiro_crew.platform import PROFILE_STANDALONE, current_context, safe_context_call
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.suggestions import recent_history_excerpt
from kiro_crew.tips_allowlist import TIP_DOC_ALLOWLIST
from kiro_crew.tips_exploratory import clean_exploratory_tips, load_exploratory_tips
from kiro_crew.tips_metrics import (
    record_context_pick,
    record_tip_feedback_metric,
    tip_metric_labels,
    tip_metric_pick,
)

# Re-exported: callers import ``tips.CatalogEntry``, while the dataclass lives in
# the import-light ``tips_pool`` so an edition composition root can build a pool
# without importing this aiohttp-bearing module.
from kiro_crew.tips_pool import (
    PUBLIC_POOL_ID,
    WITHHELD_POOL_ID,
    CatalogEntry,
    TipsPool,
)
from kiro_crew.tips_text import first_prose_paragraph, strip_decoration, truncate_summary
from kiro_crew.user_json import loads_user_json

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

# Regenerate tips every 6 hours
_REFRESH_INTERVAL_SECS = 6 * 60 * 60

# Doc selection is allowlist-based (see kiro_crew.tips_allowlist) — internal
# architecture/incident docs must never surface as user-facing tips.
_MAX_GENERATED_TIPS = 8

_PROMPT_TEMPLATE = """\
You are generating personalized feature tips for a developer assistant called Kiro Crew.

Based on the user context and the feature catalog below, generate {max_tips} tips \
for features the user would benefit from but may not know about.

IMPORTANT guidance:
1. Read the provided user context and recent memory carefully.
2. PREFER tips that are RELEVANT to what the user has been doing recently — if they \
work with cron jobs daily, tip about cron features first.
3. BUT note some features are context-independent (theme, split view, keyboard shortcuts) \
and may be suggested regardless of recent activity.

TONE — this is the most important rule. The reader is a developer mid-task; write \
like the product documentation, not like marketing:
- State plainly what the feature does and when it is useful. Nothing else.
- NO superlatives or hype ("powerful", "amazing", "supercharge", "game-changing", \
"effortlessly", "unlock", "transform", "revolutionize").
- NO exclamation marks. NO emoji. NO rhetorical questions ("Did you know...?", \
"Tired of...?").
- Do not oversell outcomes. "Runs independent tasks in parallel" is right; \
"Get results 10x faster" is wrong.
- Model the register on these real doc one-liners:
  "Schedule recurring tasks — 'every weekday at 9am give me a pipeline briefing'"
  "Spawn parallel background workers for fan-out research and multi-package work"
  "Persistent preferences, project context, and learned corrections across sessions"

ACTION — every tip must be immediately usable. Many Kiro Crew features are \
triggered by a keyboard shortcut or a Settings/config toggle, NOT by chatting; \
when so, name the EXACT key, Settings path, or config command in the body so the \
reader can act without opening docs. If the feature is invoked by asking the \
agent, put a ready-to-send message in cta_prompt.

Each tip must have:
- id: a short kebab-case identifier (e.g. "cron-scheduling-tip")
- title: the feature's plain name or its core action, under 60 chars \
(e.g. "Schedule recurring reports", not "Never miss a beat with cron!")
- feature: the feature name from the catalog
- body: 1-2 sentences; state what it does, then END with the exact action to \
take — a keyboard shortcut (e.g. press Cmd+K), a Settings path (e.g. \
Settings > Display > Appearance), a config command (e.g. \
`kirocrew config set session.pool_size 2`), or a ready-to-send message
- why: 1 factual sentence connecting it to THIS user's actual recent workflow \
(name the specific activity; if the connection is weak, pick a different feature \
rather than inventing one)
- doc: the doc filename from the catalog
- cta_prompt: a ready-to-send chat message demonstrating the feature

{language}Feature catalog:
---
{catalog}
---

User context:
---
{context}
---

Previously shown tip IDs (avoid repeating): {shown_ids}
Dismissed tip IDs (never suggest): {dismissed_ids}

Respond with ONLY a JSON array. No explanation, no markdown fences.
"""

# Filled into the ``{language}`` slot of ``_PROMPT_TEMPLATE`` when the workspace has
# an explicit UI language. A tip renders beside chrome in that language, so it
# follows the configured tag and not the language of the user context
# (``chat_title_prompt._TITLE_LANGUAGE_TEMPLATE``). ``id``, ``feature`` and ``doc`` stay as
# given: ``doc`` is matched against the catalog and doubles as the dismissal
# identity. The tag is shape- and catalog-validated by ``context.ui_language_tag``
# before it reaches the prompt.
_LANGUAGE_TEMPLATE = (
    'LANGUAGE: Write each tip\'s "title", "body" and "why" in the language of BCP-47 '
    "tag {lang}. That is the language the dashboard around the tip is rendered in, so "
    "the text must be in it even when the user context below is in another language. "
    "Keep code, commands, key names, Settings paths and product names verbatim. The "
    '"id" stays a kebab-case ASCII identifier, and "feature" and "doc" stay exactly as '
    "the catalog gives them.\n\n"
)


# ── Catalog ──


def _scan_docs_catalog() -> list[CatalogEntry]:
    """Scan kiro_crew/docs/*.md for H1 + first paragraph."""
    docs_dir = Path(__file__).parent / "docs"
    entries: list[CatalogEntry] = []
    if not docs_dir.is_dir():
        return entries
    for md in sorted(docs_dir.glob("*.md")):
        if md.name not in TIP_DOC_ALLOWLIST:
            continue
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
            mtime = md.stat().st_mtime
        except OSError:
            continue
        # Extract H1
        m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
        if not m:
            continue
        title = strip_decoration(m.group(1))
        para = first_prose_paragraph(text[m.end() :])
        if not title or not para:
            continue
        entries.append(
            CatalogEntry(feature=title, summary=truncate_summary(para), doc=md.name, mtime=mtime)
        )
    return entries


# ── State ──


@dataclass
class TipsState:
    """Persistent tips state saved to disk."""

    shown: dict[str, int] = field(default_factory=dict)  # tip_id -> count
    dismissed: list[str] = field(default_factory=list)  # permanent ack (by tip id)
    # Permanent ack by catalog doc: LLM-generated tips invent their own ids on
    # every regeneration, so id-only matching lets a dismissed feature resurface
    # under a fresh id. Doc is the stable feature identity.
    dismissed_docs: list[str] = field(default_factory=list)
    snoozed: dict[str, float] = field(default_factory=dict)  # tip_id -> snooze_ts
    # Snooze by stable doc identity: generated ids drift across regenerations,
    # so id-only snooze lets the same feature resurface under a fresh id well
    # before the 48h window expires.
    snoozed_docs: dict[str, float] = field(default_factory=dict)  # doc -> snooze_ts
    opted_out: bool = False
    # One-shot marker for _migrate_relinked_curated_state: once the pre-split
    # state repair has run, doc-level dismissals recorded AFTER the upgrade
    # (e.g. via an LLM-generated tip about the same doc) must never be lifted.
    # Defaults to True because a FRESH state has nothing predating the split:
    # only a persisted file missing the key (written by a pre-split version)
    # loads as False and gets the repair. Without this, a new install's first
    # curated+generated dismissal pair would be lifted on the next load.
    relink_migrated: bool = True
    # Provenance of the pool the cached ``tips``/``offered`` were produced from
    # (see kiro_crew.tips_pool.TipsPool). A host that gains or loses an edition
    # pool must not keep serving tips generated against the previous one — those
    # describe features this build may not have. Defaults to the public pool
    # because that is what every pre-stamp state file was generated from.
    pool_id: str = PUBLIC_POOL_ID
    last_generated: float = 0.0
    last_shown_ts: float = 0.0  # cadence gate timestamp (set on feedback, not on serve)
    tips: list[dict] = field(default_factory=list)  # type: ignore[type-arg]
    offered: dict | None = field(default=None)  # type: ignore[type-arg]  # currently offered tip dict
    # id -> doc mapping recorded when a tip is shown: 'shown' clears offered
    # and maybe_refresh() may replace st.tips before the user dismisses, so
    # without this a stale generated id could not be resolved back to its
    # stable doc identity and doc-level dismissal would silently fail.
    # Bounded: pruned to the most recent 32 entries.
    shown_docs: dict[str, str] = field(default_factory=dict)
    # In memory only, never saved. ``load_failed``: tips_state.json exists but
    # could not be read, so these are defaults that must never replace it
    # (_save_state skips the write, get_tips_cache does not keep it).
    # ``unparseable``: it was read but did not parse, so the first save keeps
    # its bytes aside as ``tips_state.json.corrupt-<UTC stamp>`` first.
    load_failed: bool = field(default=False, compare=False)
    unparseable: bool = field(default=False, compare=False)


def _state_path() -> Path:
    # Use the shared path helper: KIROCREW_HOME tilde-expansion/resolution and
    # unsafe system-directory rejection must match the rest of the config stack
    # (a raw os.environ read would split tips state from normal config for
    # custom homes containing "~").
    return config_dir() / "tips_state.json"


def _load_state() -> TipsState:
    path = _state_path()
    if not path.exists():
        return TipsState()
    try:
        raw = read_bytes_with_retry(path)
    except FileNotFoundError:
        return TipsState()
    except OSError as exc:
        # Present but unreadable (a sharing violation, EACCES, EIO): the
        # defaults serve this request, and load_failed keeps them off disk.
        logger.warning(
            "%s could not be read (%s); using defaults without saving them",
            path,
            type(exc).__name__,
        )
        return TipsState(load_failed=True)
    try:
        data = loads_user_json(raw.decode("utf-8"))
        # Structural validation: a syntactically valid but
        # non-dict/mistyped state file must degrade to defaults, not raise and
        # 500 every tips endpoint until the file is repaired by hand.
        if not isinstance(data, dict):
            logger.warning("tips_state.json has non-dict root; using defaults")
            return TipsState(unparseable=True)

        def _typed(key: str, expected: type, default):  # type: ignore[no-untyped-def]
            v = data.get(key, default)
            return v if isinstance(v, expected) else default

        def _finite(v: object, default: float = 0.0) -> float | None:
            """Coerce to a finite float; None if impossible.

            float() on a several-hundred-digit JSON int raises OverflowError,
            and a persisted-state file must never be able to crash cache init
            and 500 every tips endpoint.
            """
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return None
            try:
                f = float(v)
            except (ValueError, OverflowError):
                return None
            return f if math.isfinite(f) else None

        # Per-entry validation: container-type checks alone
        # let e.g. {"snoozed": {"x": "bad"}} through, crashing arithmetic in
        # _is_eligible with a 500 on every request until repaired by hand.
        shown_raw = _typed("shown", dict, {})
        shown = {
            k: v
            for k, v in shown_raw.items()
            if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
        }
        snoozed_raw = _typed("snoozed", dict, {})
        snoozed = {
            k: f
            for k, v in snoozed_raw.items()
            if isinstance(k, str) and (f := _finite(v)) is not None
        }
        dismissed = [d for d in _typed("dismissed", list, []) if isinstance(d, str)]
        dismissed_docs = [d for d in _typed("dismissed_docs", list, []) if isinstance(d, str)]
        shown_docs = {
            k: v
            for k, v in _typed("shown_docs", dict, {}).items()
            if isinstance(k, str) and isinstance(v, str)
        }
        snoozed_docs = {
            k: fv
            for k, v in _typed("snoozed_docs", dict, {}).items()
            if isinstance(k, str) and (fv := _finite(v)) is not None
        }

        st = TipsState(
            shown=shown,
            dismissed=dismissed,
            dismissed_docs=dismissed_docs,
            shown_docs=shown_docs,
            snoozed_docs=snoozed_docs,
            snoozed=snoozed,
            opted_out=_typed("opted_out", bool, False),
            relink_migrated=_typed("relink_migrated", bool, False),
            pool_id=_typed("pool_id", str, PUBLIC_POOL_ID) or PUBLIC_POOL_ID,
            last_generated=_finite(data.get("last_generated")) or 0.0,
            last_shown_ts=_finite(data.get("last_shown_ts")) or 0.0,
            # Saved generated tips: an older version kept a model-written
            # http(s) doc_link, which the card would render as an off-site
            # link. A .md doc_link (the relink migration's shape) stays: it
            # resolves only to the shipped docs.
            tips=[
                (
                    {**st_t, "doc_link": ""}
                    if re.match(r"^https?://", st_t.get("doc_link", ""))
                    else st_t
                )
                for t in _typed("tips", list, [])
                if (st_t := _sanitize_persisted_tip(t)) is not None
            ],
            offered=_sanitize_persisted_tip(data.get("offered")),
        )
    except (ValueError, TypeError, OverflowError):
        # ValueError covers json.JSONDecodeError and UnicodeDecodeError;
        # OverflowError defense-in-depth.
        logger.warning("%s could not be parsed; using defaults", path)
        return TipsState(unparseable=True)
    # Outside the try: a migration bug must surface as an error, not silently
    # degrade to "discard all user state" via the except above.
    _migrate_relinked_curated_state(st)
    _remove_retired_curated_state(st)
    return st


# Curated tips whose learn-more doc moved from "doc" (dismissal identity) to
# "doc_link" (rendering-only). State written by the pre-move shape can still
# carry the catalog doc as these tips' identity, keeping the cross-suppression
# the split fixes alive across the upgrade; _load_state migrates it.
_RELINKED_CURATED_DOCS: dict[str, str] = {
    "zero-token-cron": "cron-and-scheduling.md",
}

# Tips absent from the public pool. Retired ids name removed curated tips;
# retired docs name docs dropped from the tip allowlist, so a generated tip
# citing one (under whatever id it was given) is retired too.
_RETIRED_CURATED_IDS = frozenset({"subagent-parallelism"})
_RETIRED_TIP_DOCS = frozenset({"issue-radar-pipeline.md"})


def _is_retired_tip(t: object) -> bool:
    if not isinstance(t, dict):
        return False
    return t.get("id") in _RETIRED_CURATED_IDS or bool(
        {t.get("doc"), t.get("doc_link")} & _RETIRED_TIP_DOCS
    )


def _remove_retired_curated_state(st: TipsState) -> None:
    """Drop cached retired tips without transferring their feedback to new tips.

    Run on every load, independently of the one-shot doc relink repair. Keep
    dismissal, snooze and shown histories intact; they belong to the old IDs.
    Only the public pool retired these tips: an edition pool may reuse an id or
    doc for its own tip, so its state is left alone.
    """
    if st.pool_id != PUBLIC_POOL_ID:
        return
    st.tips = [t for t in st.tips if not _is_retired_tip(t)]
    if _is_retired_tip(st.offered):
        st.offered = None
    st.shown_docs = {
        tid: doc
        for tid, doc in st.shown_docs.items()
        if tid not in _RETIRED_CURATED_IDS and doc not in _RETIRED_TIP_DOCS
    }


def _migrate_relinked_curated_state(st: TipsState) -> None:
    """Repair persisted state that predates the doc -> doc_link split (one-shot).

    Two shapes can RE-RECORD the old collision after the upgrade and are
    repaired:
    - a held-over copy of the old tip (offered slot / cached pool) whose
      dismissal would re-record the catalog doc: move doc -> doc_link;
    - a shown_docs entry mapping the curated id to the catalog doc (the same
      re-recording path): drop it.

    A dismissed_docs entry recorded pre-split is deliberately NOT lifted:
    the list carries no provenance, so an entry may equally have come from
    dismissing the curated tip (collateral, liftable) or a generated tip
    about the same doc (intentional, must stand) — and shown_docs is capped
    at 32 entries, so absence of a generated-tip trace proves nothing.
    Reverting an intentional dismissal is the same harm class this split
    fixes; leaving the collateral suppression in place for pre-split users
    is the safe side of that asymmetry.

    The st.relink_migrated marker makes the repair one-shot. The marker
    persists on the next _save_state; until a save happens the repair may
    re-run, which is safe because both repairs are idempotent.

    snoozed_docs is deliberately left alone: snoozes expire on their own.
    """
    if st.relink_migrated:
        return
    candidates: list[dict] = [t for t in st.tips if isinstance(t, dict)]  # type: ignore[type-arg]
    if isinstance(st.offered, dict):
        candidates.append(st.offered)
    for tid, doc in _RELINKED_CURATED_DOCS.items():
        for t in candidates:
            if t.get("id") == tid and t.get("doc") == doc:
                t["doc"] = ""
                t["doc_link"] = doc
        if st.shown_docs.get(tid) == doc:
            del st.shown_docs[tid]
    st.relink_migrated = True


def _keep_unparseable_aside(path: Path) -> None:
    """Rename *path* to ``<name>.corrupt-<UTC stamp>`` so a save never destroys it.

    The file is renamed, never rewritten, so the copy holds the exact bytes. A
    rename that fails raises ``OSError``, the same error a failed save raises.
    """
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    suffix = 1
    while target.exists() or target.is_symlink():
        target = path.with_name(f"{path.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    try:
        path.rename(target)
    except FileNotFoundError:
        return
    logger.warning("%s could not be parsed; kept its contents at %s", path, target.name)


def _save_state(st: TipsState) -> None:
    path = _state_path()
    if st.load_failed:
        # Defaults standing in for a file that could not be read: writing them
        # would replace dismissals, snoozes and the opt-out the file holds.
        logger.debug("tips state not saved: %s could not be read at load", path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if st.unparseable:
        _keep_unparseable_aside(path)
        st.unparseable = False
    atomic_write(
        path,
        json.dumps(
            {
                "shown": st.shown,
                "dismissed": st.dismissed,
                "dismissed_docs": st.dismissed_docs,
                "shown_docs": st.shown_docs,
                "snoozed_docs": st.snoozed_docs,
                "snoozed": st.snoozed,
                "opted_out": st.opted_out,
                "relink_migrated": st.relink_migrated,
                "pool_id": st.pool_id,
                "last_generated": st.last_generated,
                "last_shown_ts": st.last_shown_ts,
                "tips": st.tips,
                "offered": st.offered,
            },
            indent=2,
        )
        + "\n",
        # Owner-only: generated tips embed memory-derived content (preferences,
        # projects, recent activity) — must not be world-readable on shared
        # machines. restrict_to_owner locks the temp file down BEFORE any content
        # reaches it (a post-rename lockdown leaves the payload readable under the
        # inherited DACL on Windows for the write window), implies
        # 0o600 on POSIX — which also corrects permissions of pre-existing 0644
        # files on the next write (atomic replace) — and applies the owner-only
        # DACL on Windows, where mode bits are a no-op. Warn-and-continue: a
        # lockdown failure must not break tips persistence, but it must be
        # visible. The linked-parent refusal restrict_to_owner also implies is
        # NOT covered by restrict_on_error — it raises unconditionally, which is
        # correct for a secret-adjacent writer and unreachable here in
        # practice: the parent is config_dir(), a trust anchor.
        restrict_to_owner=True,
        restrict_on_error="warn",
    )


# ── Cache ──


@dataclass
class TipsCache:
    """In-memory tips cache with background refresh."""

    catalog: list[CatalogEntry] = field(default_factory=list)
    # Hand-authored, action-first tips (see _load_curated_tips) — the primary
    # user-facing pool. Empty by default so unit tests that build TipsCache()
    # directly are unaffected; populated only by get_tips_cache in production.
    curated: list[dict] = field(default_factory=list)  # type: ignore[type-arg]
    # Edition curated tip ids the feedback counter may name (see
    # ``TipsPool.metric_tip_ids``); empty for the public pool, whose shipped ids
    # the counter already knows.
    metric_tip_ids: frozenset[str] = frozenset()
    # Pick weight by tip id from ``TipsPool.weights``; empty (the public pool) is the
    # uniform pick. Read by the card's weighted pick and its explore pick.
    weights: dict[str, float] = field(default_factory=dict)
    # The exploratory bank (kiro_crew.tips_exploratory), shown beside
    # "Thinking..." and never in the tip card. The public bank is never served
    # on an edition build: an edition pool replaces every public tip, and these
    # advertise public features. It serves its own ``TipsPool.exploratory``.
    exploratory: list[dict] = field(default_factory=list)  # type: ignore[type-arg]
    # Contextual tips (kiro_crew.tips_context): tip id -> triggers, public pool
    # only (empty for an edition pool). ``pick_by_tip`` remembers, in memory, how
    # the latest picks were chosen so their feedback can say so; bounded.
    context_rules: dict[str, tuple[str, ...]] = field(default_factory=dict)
    pick_by_tip: dict[str, str] = field(default_factory=dict)
    state: TipsState = field(default_factory=TipsState)
    # LoopBoundLock, not asyncio.Lock: the cache is stored on the
    # long-lived DashboardState, which outlives any single event loop.
    _lock: LoopBoundLock = field(default_factory=LoopBoundLock, repr=False)
    _task: asyncio.Task | None = field(default=None, repr=False)  # type: ignore[type-arg]


_tips_init_lock = LoopBoundLock()

# Path to the bundled pre-generated tips catalog (release-time artifact).
_BUNDLED_CATALOG_FILE = Path(__file__).resolve().parent / "data" / "tips_catalog.json"


def _clean_catalog_entry(
    feature: object, summary: object, doc: object, mtime: object
) -> CatalogEntry | None:
    """Validate one catalog entry's fields; None if it cannot be trusted.

    Shared by every catalog SOURCE — the bundled JSON and an edition-supplied
    pool — because a catalog entry reaches the same places regardless of where it
    came from: the generator prompt, the non-personalized fallback tip bodies,
    and the mtime arithmetic in ``_select_tip``. A non-string field or a
    non-finite mtime would surface there as a 500, so the check belongs with the
    type, not with one loader.
    """
    if not (isinstance(feature, str) and isinstance(summary, str) and isinstance(doc, str)):
        return None
    if not (feature and summary and doc):
        return None
    if isinstance(mtime, bool) or not isinstance(mtime, (int, float)):
        m = 0.0
    else:
        try:
            m = float(mtime)
        except (TypeError, ValueError, OverflowError):
            m = 0.0
    if not math.isfinite(m):
        m = 0.0
    return CatalogEntry(feature=feature, summary=truncate_summary(summary), doc=doc, mtime=m)


def _load_bundled_catalog() -> list[CatalogEntry] | None:
    """Load the pre-generated tips catalog shipped with the package.

    Returns None if the file is missing or corrupt (caller should fall back to live scan).
    """
    if not _BUNDLED_CATALOG_FILE.is_file():
        return None
    try:
        data = json.loads(_BUNDLED_CATALOG_FILE.read_text(encoding="utf-8"))
        # A syntactically valid but malformed catalog (list root, non-numeric
        # mtime, huge int) must degrade to the live-scan fallback, never crash
        # cache init.
        if not isinstance(data, dict):
            return None
        entries_raw = data.get("entries", [])
        if not isinstance(entries_raw, list) or not entries_raw:
            return None
        entries: list[CatalogEntry] = []
        for e in entries_raw:
            if not isinstance(e, dict):
                continue
            entry = _clean_catalog_entry(
                e.get("feature", ""), e.get("summary", ""), e.get("doc", ""), e.get("mtime", 0.0)
            )
            if entry is not None:
                entries.append(entry)
        return entries if entries else None
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        # ValueError covers json.JSONDecodeError; the rest are defense-in-depth
        # so a bad bundled file can never take down every tips endpoint.
        return None


# Path to the hand-authored, action-first tips shipped with the package.
_CURATED_FILE = Path(__file__).resolve().parent / "data" / "tips_curated.json"


def _load_curated_tips() -> list[dict]:  # type: ignore[type-arg]
    """Load the hand-authored, action-first tips shipped with the package.

    These cover approved Kiro Crew behaviors, including capabilities that also
    appear in the docs scan. Each entry is validated through the SAME field
    checks as generated tips (the allowlisted fields as strings, with optional
    fields defaulting to ""; id/title/body non-empty).
    Returns [] if the file is missing or malformed — a bad file must never
    crash cache init or take down the tips endpoints.
    """
    if not _CURATED_FILE.is_file():
        return []
    try:
        data = json.loads(_CURATED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get("tips", [])
    if not isinstance(raw, list):
        return []
    out: list[dict] = []  # type: ignore[type-arg]
    for t in raw:
        sanitized = _sanitize_persisted_tip(t)
        if sanitized is not None:
            out.append(sanitized)
    return out


def _degraded_pool() -> TipsPool | None:
    """What to serve when the edition adapter could not answer.

    Invoked only on the degrade path. The answer differs by profile, and getting
    it wrong reintroduces the leak: on a NON-standalone build, falling back to
    the public pool would serve exactly the tips this seam withholds, so a merely
    broken adapter would advertise public features on an edition host. Withhold
    instead — an empty pool is already a legal state.

    On standalone there is no other pool to withhold in favour of, so ``None``
    (the public pool) is both the correct and the only answer.
    """
    if current_context().profile == PROFILE_STANDALONE:
        return None
    return TipsPool(pool_id=WITHHELD_POOL_ID)


def _resolve_pool() -> TipsPool | None:
    """The edition's tip pool, or ``None`` for the public one.

    Fail-closed per the CPP contract: a ``PlatformCompositionError`` (a
    non-standalone host whose companion did not compose) propagates rather than
    silently handing an internal build the public pool — which is precisely the
    leak this seam exists to close. Any other adapter error degrades through
    :func:`_degraded_pool`, so tips never take the endpoints down and an edition
    host withholds rather than falling back to public tips.

    A non-``TipsPool`` return degrades the same way: an adapter that answers with
    the wrong type must not reach the cache as a half-applied override.
    """
    pool = safe_context_call(
        lambda: current_context().tips.tips_pool(),
        fallback_factory=_degraded_pool,
        log_message="edition tips pool unavailable; degrading",
    )
    if pool is not None and not isinstance(pool, TipsPool):
        logger.warning(
            "TipsProvider.tips_pool() returned %s, expected TipsPool; degrading",
            type(pool).__name__,
        )
        return _degraded_pool()
    return pool


def _sanitize_pool(pool: TipsPool) -> tuple[list[dict], list[CatalogEntry]]:  # type: ignore[type-arg]
    """Validate an edition pool's entries through the SAME checks as public ones.

    An edition adapter is in-process and trusted for INTENT, but not for shape:
    it may load its pool from a packaged JSON file or build it in a composition
    root, so it can carry the same malformed entries a bundled file can. The
    public paths already gate that (``_load_curated_tips`` runs every entry
    through ``_sanitize_persisted_tip``; the bundled loader validates catalog
    fields), and skipping it here would mean a curated entry with a non-string
    ``id`` reaching ``_is_eligible``, where the unhashable value raises inside the
    snooze lookup and turns every ``/api/tips/*`` request into a 500. A bad entry
    must be dropped, exactly as it is on the public path.

    Drops are logged with counts: silently serving 3 of 5 tips would otherwise
    look to an edition author like their pool loaded fine.
    """
    curated: list[dict] = []  # type: ignore[type-arg]
    for t in pool.curated:
        sanitized = _sanitize_persisted_tip(t)
        if sanitized is not None:
            curated.append(sanitized)
    catalog: list[CatalogEntry] = []
    for e in pool.catalog:
        entry = _clean_catalog_entry(
            getattr(e, "feature", None),
            getattr(e, "summary", None),
            getattr(e, "doc", None),
            getattr(e, "mtime", 0.0),
        )
        if entry is not None:
            catalog.append(entry)
    dropped_curated = len(pool.curated) - len(curated)
    dropped_catalog = len(pool.catalog) - len(catalog)
    if dropped_curated or dropped_catalog:
        logger.warning(
            "tips pool %r: dropped %d malformed curated tip(s) and %d malformed "
            "catalog entry/entries",
            pool.pool_id,
            dropped_curated,
            dropped_catalog,
        )
    return curated, catalog


def _sanitize_pool_exploratory(
    pool: TipsPool,
    curated: list[dict],  # type: ignore[type-arg]
    catalog: list[CatalogEntry],
) -> list[dict]:  # type: ignore[type-arg]
    """The pool's exploratory tips that pass the public bank's checks.

    A tip whose id is also a card tip of the pool is dropped too: both lists
    share one dismissal store, and feedback for an id in this bank is read as a
    thinking-row reaction, so a shared id would dismiss a card tip with it and
    leave its card impression uncounted. The card ids are the curated ids and
    the ids the catalog fallback derives from each doc (``X.md`` becomes
    ``X-tip``).
    """
    served = {t.get("id") for t in curated}
    served |= {e.doc.replace(".md", "-tip") for e in catalog}
    valid = clean_exploratory_tips(pool.exploratory)
    tips = [dict(t) for t in valid if t["id"] not in served]
    dropped = len(pool.exploratory) - len(tips)
    if dropped:
        logger.warning(
            "tips pool %r: dropped %d malformed or duplicate exploratory tip(s)",
            pool.pool_id,
            dropped,
        )
    return tips


# A tip id the feedback counter may carry as a name: a lowercase slug, the shape
# every shipped curated id has.
_METRIC_TIP_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_METRIC_TIP_ID_MAX_CHARS = 64


def _pool_metric_tip_ids(pool: TipsPool, curated: list[dict]) -> frozenset[str]:  # type: ignore[type-arg]
    """The ids in ``pool.metric_tip_ids`` that the feedback counter may name.

    Kept only when the id is a short slug AND a curated tip of this pool that
    passed validation, so the edition cannot name a tip it does not serve and
    the value is always one the edition ships. Anything else is dropped, never
    an error: a bad entry costs one name in the metrics, not the pool.
    """
    served = {t.get("id") for t in curated}
    return frozenset(
        i
        for i in pool.metric_tip_ids
        if isinstance(i, str)
        and len(i) <= _METRIC_TIP_ID_MAX_CHARS
        and _METRIC_TIP_ID_RE.fullmatch(i)
        and i in served
    )


def _reconcile_pool(st: TipsState, pool_id: str) -> bool:
    """Drop cached tips that were generated against a DIFFERENT pool.

    Returns True when state changed (caller persists). The generated pool,
    the outstanding offered tip, and the generation timestamp go; a fresh
    generation runs against the active catalog on the next refresh check.

    The split here is between USER INTENT and CACHE, not between "old" and "new".

    Dismissals and snoozes are intent, and they SURVIVE — but they are read
    through :func:`_scoped`, so one pool's dismissal cannot suppress another
    pool's same-named tip. Both halves are needed: clearing them would silently
    un-dismiss tips the user already refused (and would refuse again if the host
    switches back), while keeping them in one flat namespace would let a
    dismissed public ``cron-tip`` suppress an unrelated edition ``cron-tip`` the
    user never saw. Surviving is correct; being globally visible was not.

    ``shown_docs`` is cache, and it is CLEARED. It maps a tip id to the doc it was
    shown with, purely so a dismissal arriving after a regeneration can still
    resolve its stable doc identity. Every entry in it necessarily describes a tip
    from the pool being discarded, and tip ids are author-chosen slugs, so two
    pools can name the same id. Keeping the map lets a docless tip in the NEW pool
    resolve through a colliding id to the OLD pool's doc, and
    ``api_tips_feedback`` then records that doc in ``dismissed_docs`` — a
    permanent dismissal of an unrelated feature the user never refused. Nothing is
    lost by dropping it: the offered slot is cleared in the same breath, so no tip
    from the old pool can still be acted on.
    """
    if st.pool_id == pool_id:
        return False
    logger.info(
        "tips pool changed (%s -> %s); discarding tips generated against the previous pool",
        st.pool_id,
        pool_id,
    )
    st.pool_id = pool_id
    st.tips = []
    st.offered = None
    st.shown_docs = {}
    st.last_generated = 0.0
    return True


async def get_tips_cache(state: DashboardState) -> TipsCache:
    """Get or create the tips cache on the state object (async: offloads IO)."""
    if not hasattr(state, "_tips_cache"):
        async with _tips_init_lock:
            if not hasattr(state, "_tips_cache"):
                loop = asyncio.get_running_loop()
                pool = await loop.run_in_executor(None, _resolve_pool)
                catalog: list[CatalogEntry]
                metric_tip_ids: frozenset[str] = frozenset()
                exploratory: list[dict] = []  # type: ignore[type-arg]
                context_rules: dict[str, tuple[str, ...]] = {}
                weights: dict[str, float] = {}
                if pool is not None:
                    # Full replacement: neither the bundled/scanned public
                    # catalog nor the bundled curated file is consulted, so no
                    # public feature can be advertised on this build. Entries go
                    # through the same validation as the public pool's.
                    curated, catalog = await loop.run_in_executor(None, _sanitize_pool, pool)
                    pool_id = pool.pool_id
                    served = {str(t.get("id", "")) for t in curated}
                    weights = {k: v for k, v in pool.weights.items() if k in served}
                    metric_tip_ids = _pool_metric_tip_ids(pool, curated)
                    exploratory = _sanitize_pool_exploratory(pool, curated, catalog)
                    # The edition ships its exploratory bank as a fixed list of
                    # slug ids, so every served id may name the counter's feature.
                    metric_tip_ids |= {
                        str(t["id"])
                        for t in exploratory
                        if len(str(t["id"])) <= _METRIC_TIP_ID_MAX_CHARS
                    }
                    logger.debug(
                        "Tips pool %r composed by the edition (%d curated, %d catalog, "
                        "%d exploratory)",
                        pool_id,
                        len(curated),
                        len(catalog),
                        len(exploratory),
                    )
                else:
                    pool_id = PUBLIC_POOL_ID
                    # Prefer bundled catalog; fall back to live docs scan if missing/corrupt
                    bundled = await loop.run_in_executor(None, _load_bundled_catalog)
                    if bundled is not None:
                        catalog = bundled
                        logger.debug(
                            "Tips catalog loaded from bundled data (%d entries)", len(catalog)
                        )
                    else:
                        logger.debug(
                            "Bundled tips catalog unavailable; falling back to live docs scan"
                        )
                        catalog = await loop.run_in_executor(None, _scan_docs_catalog)
                    curated = await loop.run_in_executor(None, _load_curated_tips)
                    exploratory = [
                        dict(t) for t in await loop.run_in_executor(None, load_exploratory_tips)
                    ]
                    context_rules = tips_context.load_rules(
                        t["id"] for t in [*curated, *exploratory]
                    )
                st = await loop.run_in_executor(None, _load_state)
                if _reconcile_pool(st, pool_id):
                    # The reconciliation that matters already happened IN MEMORY,
                    # so a failed write costs only re-running it next boot. Before
                    # this seam, get_tips_cache wrote nothing at all; letting the
                    # write raise here would make an unwritable data home turn
                    # every /api/tips/* request into a 500, which is strictly
                    # worse than an unpersisted stamp.
                    try:
                        await loop.run_in_executor(None, _save_state, st)
                    except Exception:
                        logger.warning(
                            "could not persist the tips pool stamp; continuing with "
                            "the reconciled in-memory state (it will be redone next "
                            "boot)",
                            exc_info=True,
                        )
                cache = TipsCache()
                cache.catalog = catalog
                cache.curated = curated
                cache.metric_tip_ids = metric_tip_ids
                cache.weights = weights
                cache.exploratory = exploratory
                cache.context_rules = context_rules
                cache.state = st
                if st.load_failed:
                    # Serve this request from defaults, but keep nothing: the
                    # next request reads the file again.
                    return cache
                state._tips_cache = cache  # type: ignore[attr-defined]
    return state._tips_cache  # type: ignore[attr-defined]


# ── Selection (weighted-random, newer-biased) ──


def _relative_weights(
    tips: list[dict],  # type: ignore[type-arg]
    pick_weights: dict[str, float] | None,
) -> list[float]:
    """Each tip's pick weight divided by the largest among *tips*, so the sum cannot overflow.

    Only the ratios matter to a weighted draw. All 1.0 without *pick_weights*.
    """
    raw = [(pick_weights or {}).get(t.get("id", ""), 1.0) for t in tips]
    top = max(raw, default=1.0)
    return [w / top for w in raw]


def _select_tip(
    candidates: list[dict],  # type: ignore[type-arg]
    catalog: list[CatalogEntry],
    recency_decay: float = 0.6,
    rng: random.Random | None = None,
    pick_weights: dict[str, float] | None = None,
) -> dict | None:  # type: ignore[type-arg]
    """Pick one tip via weighted-random with newer-biased weights.

    Weight = recency_decay ** tier, where the tier ranks a tip's catalog recency
    (doc file mtime) among the distinct mtimes present, newest first. Tips
    sharing an mtime are equally recent and so share a tier and a weight. A tip
    with no catalog doc or id match has no recency signal; all such tips share
    the oldest tier. A tip's weight is multiplied by its entry in *pick_weights*
    (``TipsPool.weights``), 1.0 when it has none.
    """
    if not candidates:
        return None

    if rng is None:
        rng = random.Random()

    # Build mtime lookups from catalog: key by doc filename (authoritative —
    # LLM-generated tips carry the catalog doc in "doc" but usually invent
    # their own id, so id-keyed lookup alone would leave them no recency)
    # and by the catalog-derived id (for catalog fallback
    # tips whose doc field may have been sanitized away).
    mtime_by_doc: dict[str, float] = {entry.doc: entry.mtime for entry in catalog}
    mtime_by_id: dict[str, float] = {
        entry.doc.replace(".md", "-tip"): entry.mtime for entry in catalog
    }

    def _tip_mtime(t: dict) -> float:  # type: ignore[type-arg]
        doc = t.get("doc", "")
        if doc in mtime_by_doc:
            return mtime_by_doc[doc]
        tid = t.get("id", "")
        if tid in mtime_by_id:
            return mtime_by_id[tid]
        # Unknown provenance (a curated tip carries no catalog doc): no recency
        # signal, so all such tips share the oldest tier and are picked
        # uniformly within it. List position must not rank them.
        return 0.0

    mtimes = {id(t): _tip_mtime(t) for t in candidates}

    # Sort candidates newest-first by mtime
    sorted_candidates = sorted(candidates, key=lambda t: mtimes[id(t)], reverse=True)

    # Compute weights: recency_decay ** tier, where the tier is the rank of the
    # candidate's mtime among the DISTINCT mtimes (tier 0 = newest).
    #
    # Ranking by list position instead would make a stable sort's tie order --
    # catalog insertion order, i.e. alphabetical by doc filename -- decide
    # exposure among tips that are equally recent. One commit that edits many
    # docs gives them all the same commit time, and the tail of that tie group
    # would sit at 0.6**20 and never surface. Equally recent tips carry equal weight.
    tier_of = {
        mtime: tier
        for tier, mtime in enumerate(sorted({mtimes[id(t)] for t in candidates}, reverse=True))
    }
    relative = _relative_weights(sorted_candidates, pick_weights)
    weights = [
        recency_decay ** tier_of[mtimes[id(t)]] * relative[i]
        for i, t in enumerate(sorted_candidates)
    ]
    total = sum(weights)
    if total == 0:
        return sorted_candidates[0]

    # Weighted random selection
    r = rng.random() * total
    cumulative = 0.0
    for i, w in enumerate(weights):
        cumulative += w
        if r <= cumulative:
            return sorted_candidates[i]
    return sorted_candidates[-1]


# ── Context & Generation ──


def _build_context(state: DashboardState) -> str:
    """Assemble context for the tips prompt from memory and recent activity."""
    parts: list[str] = []
    try:
        # The GLOBAL store by name, not by omission. This surface summarizes the
        # operator's own memory for a dashboard panel, so it stays on the v1
        # path deliberately rather than inheriting whichever crew spoke last.
        memory = ContextBuilder.get_memory_for(memory_store=DEFAULT_MEMORY_STORE)
        prefs = memory.read_preferences()
        if prefs and prefs.strip() != "# User Preferences\n\n<!-- Learned from conversations -->":
            parts.append(f"## User Preferences\n{prefs[:2000]}")
        projects = memory.read_projects()
        if projects and projects.strip() != "# Active Projects\n\n<!-- Current work context -->":
            parts.append(f"## Active Projects\n{projects[:3000]}")
        recent_history = memory.read_recent_history(days=2)
        if recent_history:
            parts.append(
                f"## Recent Activity (newest first)\n{recent_history_excerpt(recent_history)}"
            )
    except Exception:
        logger.debug("Failed to read memory for tips", exc_info=True)
    return "\n\n".join(parts)


# The ONLY fields a tip dict may carry end-to-end (parse → persist → serve).
# _parse_tips projects onto exactly this set so unknown/nested LLM output can
# never bypass string redaction or reach the dashboard.
#
# "doc" and "doc_link" split two jobs that must not share one field: "doc" is
# the tip's DISMISSAL IDENTITY (recorded into dismissed_docs / snoozed_docs and
# consulted by _is_eligible), while "doc_link" is purely a rendering hint for
# the dashboard's "learn more" link and is never read by the dismissal path.
# A curated tip that links a doc the catalog also owns must use "doc_link", so
# dismissing it cannot suppress the catalog's own tip for that doc.
_TIP_ALLOWED_FIELDS = ("id", "feature", "title", "body", "why", "doc", "doc_link", "cta_prompt")

# Fields that may be absent from older persisted state or curated entries:
# validation defaults a missing value to "" instead of rejecting the tip, so
# tips authored before the field existed keep loading.
_TIP_OPTIONAL_FIELDS = ("doc_link",)


def _parse_tips(
    text: str, allowed_docs: "set[str] | None" = None
) -> list[dict]:  # type: ignore[type-arg]
    """Parse LLM response into a list of tip dicts.

    ``allowed_docs`` anchors a generated tip to the catalog it was generated
    from: a tip whose ``doc`` is not one of these is dropped. Restricting the
    catalog handed to the generator is what stops a public feature being OFFERED
    to the model, but it does not constrain what the model writes — so without
    this a hallucinated public feature comes back as a shape-valid tip and is
    served, which on an edition build is the unreachable-feature card the pool
    replacement exists to remove. The catalog is already in hand at the call
    site, so the check is free.

    A tip with no ``doc`` is dropped under this rule too: it carries no
    verifiable provenance, and the prompt asks for a catalog filename.

    ``None`` (the default) disables the check, which keeps the function usable
    for callers that have no catalog to anchor against. This closes MOST of the
    channel, not all of it — a tip's prose could still name something absent
    while citing a valid doc.
    """
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:])
        text = text.strip()
    try:
        result = json.loads(text)
        if isinstance(result, list):
            valid = []
            unanchored = 0
            for t in result:
                if not isinstance(t, dict):
                    continue
                if not _validate_tip_fields(t):
                    continue
                # Allowlist projection: keep ONLY the
                # allowed string fields. Unknown/extra fields from the
                # LLM (including nested dicts) would bypass _redact_tips's
                # string-only redaction and reach persistence + the dashboard.
                t = {k: t[k] for k in _TIP_ALLOWED_FIELDS}
                # The dashboard renders an http(s) doc_link as an off-site
                # "Learn more" link, so only hand-authored tips may carry one: a
                # generated tip keeps a docs-filename doc_link and loses a URL.
                if re.match(r"^https?://", t["doc_link"]):
                    t["doc_link"] = ""
                _sanitize_tip_links(t)
                # Applied AFTER link sanitization, so a doc this rejects cannot
                # be smuggled past in a shape the sanitizer would have blanked.
                if allowed_docs is not None and t.get("doc", "") not in allowed_docs:
                    unanchored += 1
                    continue
                valid.append(t)
            if unanchored:
                logger.info(
                    "dropped %d generated tip(s) naming a doc outside the active catalog",
                    unanchored,
                )
            return valid[:_MAX_GENERATED_TIPS]
    except (json.JSONDecodeError, TypeError):
        pass
    logger.warning("Failed to parse tips response (%d chars, content withheld)", len(text))
    return []


# Field length limits for LLM-generated tip dicts
_TIP_FIELD_LIMITS: dict[str, int] = {
    "id": 100,
    "feature": 200,
    "title": 200,
    "body": 1000,
    "why": 1000,
    "doc": 1000,
    "doc_link": 1000,
    "cta_prompt": 1000,
}

_TIP_REQUIRED_NONEMPTY = ("id", "title", "body")


def _sanitize_tip_links(t: dict) -> None:  # type: ignore[type-arg]
    """Clear a doc/doc_link value that is neither an http(s) URL nor a relative
    .md filename. Applied to generated AND persisted/curated tips so the
    link-shape invariant holds regardless of where a tip came from; the
    dashboard re-validates before rendering (defense in depth).
    """
    for link_field in ("doc", "doc_link"):
        val = t.get(link_field, "")
        if (
            isinstance(val, str)
            and val
            and not (re.match(r"^https?://", val) or re.match(r"^[\w./-]+\.md$", val))
        ):
            t[link_field] = ""


def _sanitize_persisted_tip(t: object) -> dict | None:  # type: ignore[type-arg]
    """Normalize a tip dict loaded from disk through the SAME validation as
    generated tips: required string fields, length caps,
    allowlist projection, link-shape sanitization. Returns None for anything
    invalid — a malformed persisted tip like {"id": []} must be discarded,
    not crash _is_eligible with a 500 on every request.
    """
    if not isinstance(t, dict):
        return None
    if not _validate_tip_fields(t):
        return None
    out = {k: t[k] for k in _TIP_ALLOWED_FIELDS}
    _sanitize_tip_links(out)
    action = _sanitize_tip_action(t.get("action"))
    if action is not None:
        out["action"] = action
    return out


def _validate_tip_fields(t: dict) -> bool:  # type: ignore[type-arg]
    """Validate that all tip fields are strings within length bounds.

    Fields in _TIP_OPTIONAL_FIELDS default to "" when absent (or null) so
    entries authored before a field existed keep loading; a present
    non-string value still rejects the tip.
    """
    required = _TIP_ALLOWED_FIELDS
    for k in required:
        v = t.get(k)
        if v is None and k in _TIP_OPTIONAL_FIELDS:
            t[k] = v = ""
        if not isinstance(v, str):
            return False
        limit = _TIP_FIELD_LIMITS.get(k, 1000)
        if len(v) > limit:
            t[k] = v[:limit]  # truncate rather than reject
    # Non-empty check for critical fields
    for k in _TIP_REQUIRED_NONEMPTY:
        if not t.get(k, "").strip():
            return False
    return True


# Optional per-tip action button. A single 'route' kind for now: a button that
# navigates to an internal dashboard path (the exact settings tab/control, a
# page, etc.). Validated separately from the flat string fields because it is
# a nested object. Absent/invalid -> no button rendered. Curated tips carry
# hand-authored actions; LLM-generated tips never get one, so no invented route
# can reach the client.
_TIP_ACTION_KINDS = ("route",)
_TIP_ACTION_LABEL_MAX = 40
_TIP_ACTION_ROUTE_MAX = 200


def _sanitize_tip_action(obj: object) -> dict | None:  # type: ignore[type-arg]
    """Validate an optional tip action object; return a clean projected dict or
    None (no button). Strict: kind must be known, label a short non-empty
    string, and route an INTERNAL path (leading '/', not '//', no scheme) so a
    value can never drive an off-origin or open-redirect navigation.
    """
    if not isinstance(obj, dict):
        return None
    if obj.get("kind") not in _TIP_ACTION_KINDS:
        return None
    label = obj.get("label")
    if not isinstance(label, str) or not label.strip() or len(label) > _TIP_ACTION_LABEL_MAX:
        return None
    route = obj.get("route")
    if (
        not isinstance(route, str)
        or not route.startswith("/")
        or route.startswith("//")
        or "://" in route
        or len(route) > _TIP_ACTION_ROUTE_MAX
    ):
        return None
    return {"kind": "route", "label": label, "route": route}


def _redact_tips(tips: list[dict]) -> list[dict]:  # type: ignore[type-arg]
    """Apply security redaction to each tip field."""
    result = []
    for t in tips:
        redacted: dict = {}  # type: ignore[type-arg]
        for k, v in t.items():
            if isinstance(v, str):
                v, _ = redact_exfiltration_urls(v)
                v, _ = redact_credentials(v)
            redacted[k] = v
        result.append(redacted)
    return result


def _fallback_tips(catalog: list[CatalogEntry], st: TipsState) -> list[dict]:  # type: ignore[type-arg]
    """Non-personalized tips from catalog when bg session unavailable."""
    tips = []
    for entry in catalog:
        tid = entry.doc.replace(".md", "-tip")
        if _scoped(st, tid) in st.dismissed:
            continue
        tips.append(
            {
                "id": tid,
                "feature": entry.feature,
                "title": entry.feature,
                "body": entry.summary,
                "why": "",
                "doc": entry.doc,
                "doc_link": "",
                "cta_prompt": f"Tell me about {entry.feature}",
            }
        )
    return tips


# Separator between a pool stamp and a dismissal key. A unit separator cannot
# occur in a tip id (author-chosen slug) or a doc filename, so it cannot be
# forged from either half.
_SCOPE_SEP = "\x1f"


def _scoped(st: TipsState, key: str) -> str:
    """Namespace a dismissal/snooze key to the pool whose tip it identifies.

    Dismissal state is persistent and GLOBAL, while a tip id is an author-chosen
    slug and a doc is a filename — so two pools can independently name
    ``cron-tip`` or ``channels.md``. Without scoping, dismissing one pool's tip
    permanently suppresses the other pool's unrelated tip of the same name, which
    the user never saw and never refused. That is why dismissals can survive a
    pool switch (they are the user's intent, and must be honoured again if the
    host switches back) yet must not be read across pools.

    Public keys stay BARE. That keeps the public build byte-identical and makes
    migration free: every state file written before this existed was the public
    pool's, so its unprefixed entries are already correctly scoped.

    ``shown`` is deliberately left unscoped — it is a display counter feeding the
    generator prompt, gates nothing, and a collision there merely merges two
    counts. Only the fields that decide ELIGIBILITY are namespaced.
    """
    if st.pool_id == PUBLIC_POOL_ID:
        return key
    return f"{st.pool_id}{_SCOPE_SEP}{key}"


def _is_eligible(
    tip: dict, st: TipsState, now: float, snooze_hours: float  # type: ignore[type-arg]
) -> bool:
    """Check if a tip is eligible (not dismissed, not actively snoozed).

    Every lookup is scoped to the active pool (see :func:`_scoped`), so one
    pool's dismissal cannot suppress another pool's same-named tip.
    """
    tid = _scoped(st, tip.get("id", ""))
    if tid in st.dismissed:
        return False
    # Doc-level dismissal: stable across LLM regenerations that invent new ids.
    # Keys on "doc" ONLY — "doc_link" is a rendering hint and never suppresses,
    # so a curated tip linking a catalog doc cannot take that doc's tip down.
    raw_doc = tip.get("doc", "")
    doc = _scoped(st, raw_doc) if raw_doc else ""
    if doc and doc in st.dismissed_docs:
        return False
    if tid in st.snoozed:
        snooze_ts = st.snoozed[tid]
        if now - snooze_ts < snooze_hours * 3600:
            return False
    if doc and doc in st.snoozed_docs and now - st.snoozed_docs[doc] < snooze_hours * 3600:
        return False
    return True


def _offer_to_replay(
    cache: TipsCache,
    offered: dict,  # type: ignore[type-arg]
    generated_on: bool,
) -> dict | None:  # type: ignore[type-arg]
    """The tip to serve again for a saved offer, or None to drop the offer.

    A hand-written offer is replayed from the current hand-written entry, so a saved
    copy never shows older text or lacks a button the entry now has. A saved catalog
    fallback tip is replayed when it equals what the catalog builds for its id. Any
    other saved offer is replayed only with ``dashboard.tips_generated`` on; with it
    off it is dropped and a new tip is picked, since it may be model-written (its id
    can be one a catalog fallback tip also uses). An offer with no hand-written
    match is replayed without an http(s) ``doc_link``, which only a hand-written tip
    may set.
    """
    offered_id = offered.get("id", "")
    for t in cache.curated:
        if isinstance(t, dict) and t.get("id") == offered_id:
            return t
    if generated_on:
        if re.match(r"^https?://", str(offered.get("doc_link", ""))):
            return {**offered, "doc_link": ""}
        return offered
    for fallback in _redact_tips(_fallback_tips(cache.catalog, cache.state)):
        if fallback == offered:
            return fallback
    return None


def _pick_counts(st: TipsState, tips: list[dict]) -> dict[str, int]:  # type: ignore[type-arg]
    """How often each of *tips* was picked in the active pool, by tip id.

    ``shown`` keys follow :func:`_scoped`, so a tip id two pools both use keeps one
    count per pool, and the public pool's keys stay bare.
    """
    return {
        tid: st.shown.get(_scoped(st, tid), 0)
        for t in tips
        if isinstance(tid := t.get("id", ""), str)
    }


def _active_pool_shown(st: TipsState) -> list[str]:
    """The active pool's picked tip ids, with the pool scope stripped (generator prompt only)."""
    prefix = "" if st.pool_id == PUBLIC_POOL_ID else f"{st.pool_id}{_SCOPE_SEP}"
    if prefix:
        return [k[len(prefix) :] for k in st.shown if k.startswith(prefix)]
    return [k for k in st.shown if _SCOPE_SEP not in k]


def _active_pool_dismissals(st: TipsState) -> list[str]:
    """The active pool's dismissed tip ids, with the pool scope stripped.

    For the generator prompt only. Another pool's dismissals are irrelevant to
    this pool's catalog, and handing the model raw scoped keys would put a
    separator-joined internal string in the prompt.
    """
    prefix = "" if st.pool_id == PUBLIC_POOL_ID else f"{st.pool_id}{_SCOPE_SEP}"
    out: list[str] = []
    for key in st.dismissed:
        if prefix:
            if key.startswith(prefix):
                out.append(key[len(prefix) :])
        elif _SCOPE_SEP not in key:
            out.append(key)
    return out


async def generate_tips(state: DashboardState) -> list[dict]:  # type: ignore[type-arg]
    """Generate personalized tips using the background kiro-cli session."""
    cache = await get_tips_cache(state)
    loop = asyncio.get_running_loop()
    context = await loop.run_in_executor(None, _build_context, state)
    catalog_text = "\n".join(f"- {e.feature} ({e.doc}): {e.summary}" for e in cache.catalog)
    if not catalog_text:
        return []

    st = cache.state
    loop2 = asyncio.get_running_loop()
    cfg = await loop2.run_in_executor(None, KiroCrewConfig.load)
    tips_model = cfg.dashboard.tips_model
    ui_language = ui_language_tag(cfg)
    prompt = _PROMPT_TEMPLATE.format(
        max_tips=_MAX_GENERATED_TIPS,
        catalog=catalog_text,
        context=context or "(no user context available)",
        shown_ids=", ".join(_active_pool_shown(st)) or "none",
        dismissed_ids=", ".join(_active_pool_dismissals(st)) or "none",
        language=_LANGUAGE_TEMPLATE.format(lang=ui_language) if ui_language else "",
    )

    # Delegate acquire / pin-model / drive / reject-tools / destroy — and the
    # reactive model-rejection fallback — to run_bg_oneliner.
    # tips_model (default "auto") is resolved at the wire chokepoint; a rejected
    # model is retried once against the advertised list. Any failure or timeout
    # degrades to the catalog fallback.
    try:
        text = await run_bg_oneliner(
            state.sessions, prompt, model=tips_model, sel_source="tips", timeout=90
        )
    except Exception as exc:
        log_background_failure(logger, "Tips generation failed; using catalog fallback", exc)
        return _fallback_tips(cache.catalog, st)

    tips = _parse_tips(text, allowed_docs={e.doc for e in cache.catalog})
    if tips:
        tips = _redact_tips(tips)
        logger.info("Generated %d personalized tips", len(tips))
        return tips

    return _fallback_tips(cache.catalog, st)


async def refresh_tips(state: DashboardState, cache: TipsCache) -> None:
    """Background task: regenerate tips.

    Generation runs OUTSIDE the cache lock so handlers are never blocked.
    """
    try:
        tips = await generate_tips(state)
    except Exception as exc:
        log_background_failure(logger, "Tips generation failed", exc)
        return
    async with cache._lock:
        cache.state.tips = tips
        cache.state.last_generated = time.time()
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, _save_state, cache.state)


async def maybe_refresh(state: DashboardState, cache: TipsCache) -> None:
    """Trigger a background refresh if tips are stale.

    Not while Kiro's per-user rate limit is in force: the call would be throttled
    and its fallback would replace the cached tips for the whole interval. The
    first poll after the pause regenerates.
    """
    now = time.time()
    if now - cache.state.last_generated < _REFRESH_INTERVAL_SECS:
        return
    if cache._task and not cache._task.done():
        return
    if user_rate_limit_pauses_background(state.sessions):
        return
    task = asyncio.create_task(refresh_tips(state, cache))
    cache._task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


# ── HTTP Handlers ──


async def api_tips_next(request: web.Request) -> web.Response:
    """GET /api/tips/next — return the next tip + glow flag.

    Returns JSON: {"tip": <tip-or-null>, "glow": <bool>}, plus
    "doc_link_urls": true whenever a tip is served.
    - glow=true ONLY when cadence gate is open AND eligible tip exists.
    - doc_link_urls=true says this gateway serves an http(s) doc_link only
      from a hand-authored pool (generated tips have theirs cleared), so the
      dashboard may render it as a URL. Without it (an older gateway, during
      an update that stages the new dashboard first) the dashboard resolves
      doc_link as a docs filename only.
    - 204 only for flag-off / optout.

    Offered-tip persistence: once a tip is selected, it is persisted as state["offered"]
    and re-served on every GET until the user provides feedback (ack/snooze/dismiss).
    last_shown_ts is set ONLY on feedback, not on serve.
    """
    state: DashboardState = request.app["state"]

    loop = asyncio.get_running_loop()
    cfg = await loop.run_in_executor(None, KiroCrewConfig.load)
    if not cfg.dashboard.tips_enabled:
        return web.Response(status=204)

    cache = await get_tips_cache(state)
    st = cache.state

    if st.opted_out or st.load_failed:
        # load_failed: the saved state (an opt-out, the cadence, a running
        # generation) is unknown, so serve nothing and start no generation
        # until a read succeeds.
        return web.Response(status=204)

    # Trigger background refresh if stale. Only with model-written tips on: the
    # refresh reads recent activity and spends a model call on tips the card
    # would not pick.
    if cfg.dashboard.tips_generated is True:
        await maybe_refresh(state, cache)

    now = time.time()
    cadence_hours = cfg.dashboard.tips_cadence_hours
    snooze_hours = cfg.dashboard.tips_snooze_hours
    recency_decay = cfg.dashboard.tips_recency_decay

    # Contextual tips: read the closed local signals once, off the loop and
    # outside the lock, and only when a new tip may be picked. Not at all with
    # the setting off, so selection below is then exactly what it was.
    signals: tips_context.Signals | None = None
    if (
        cfg.dashboard.tips_contextual is True
        and cache.context_rules
        and not st.offered
        and now - st.last_shown_ts >= cadence_hours * 3600
    ):
        # The Explore panel is a preview the browser turns on, so only a browser that
        # says it shows Explore (?explore=1) holds tips back for its rows.
        explore_visible = bool(
            cfg.dashboard.milestones_enabled and request.query.get("explore") == "1"
        )
        signals = await loop.run_in_executor(
            None, tips_context.read_signals, explore_visible, getattr(state, "sessions", None)
        )

    # Which arm of the rotation this install is in (see tips_rotation): read off
    # the loop, and whenever the cadence is open: a saved offer found ineligible
    # under the lock is replaced by a fresh pick, which needs the arm too.
    arm = tips_rotation.ARM_OTHER
    if now - st.last_shown_ts >= cadence_hours * 3600:
        arm = await loop.run_in_executor(
            None, tips_rotation.current_arm, cfg.dashboard.tips_rotation is True
        )

    # Hold the lock across the whole inspect→select→persist transaction so two
    # concurrent tabs cannot both observe "no offered tip + cadence open" and
    # overwrite each other's selection (single-offer contract). Everything under
    # the lock is fast (list filters + one small file write) — the long LLM
    # generation path lives in maybe_refresh's background task, NOT here.
    async with cache._lock:
        # An opt-out saved while the arm was being read wins over a pick made after it.
        if st.opted_out:
            return web.Response(status=204)
        # If there is an outstanding offered tip, re-serve it (unless it became ineligible)
        if st.offered and isinstance(st.offered, dict):
            offered_id = st.offered.get("id", "")
            replay = _offer_to_replay(cache, st.offered, cfg.dashboard.tips_generated is True)
            if replay is not None and offered_id and _is_eligible(replay, st, now, snooze_hours):
                offered_tip = _redact_tips([replay])[0]
                return web.json_response({"tip": offered_tip, "glow": True, "doc_link_urls": True})
            # Offered tip became ineligible (dismissed/snoozed externally) — clear it
            st.offered = None
            await loop.run_in_executor(None, _save_state, st)

        # Cadence gate: has enough time passed since last feedback?
        cadence_open = (now - st.last_shown_ts) >= (cadence_hours * 3600)

        if not cadence_open:
            return web.json_response({"tip": None, "glow": False})

        # Gather eligible candidates. Curated actionable tips (hand-authored
        # and action-first) are the primary pool; LLM-generated tips augment
        # them. Dedupe by id — curated wins.
        curated_candidates = [t for t in cache.curated if _is_eligible(t, st, now, snooze_hours)]
        curated_ids = {t.get("id", "") for t in curated_candidates}
        # Model-written tips join the pool only with dashboard.tips_generated on
        # (off by default), and then the background generator runs too; with it
        # off, st.tips keeps whatever it last held and nothing here reads it.
        generated_candidates = (
            [
                t
                for t in st.tips
                if _is_eligible(t, st, now, snooze_hours) and t.get("id", "") not in curated_ids
            ]
            if cfg.dashboard.tips_generated is True
            else []
        )
        candidates = curated_candidates + generated_candidates
        if not candidates:
            # Last resort: doc-scan catalog fallback (descriptive, not action-first)
            candidates = [
                t
                for t in _fallback_tips(cache.catalog, st)
                if _is_eligible(t, st, now, snooze_hours)
            ]

        if not candidates:
            return web.json_response({"tip": None, "glow": False})

        # Contextual pick (setting on): a curated tip whose trigger matches wins.
        # A tip that introduces a feature whose Explore row is open is held back.
        # No match leaves the blend below as it was.
        if signals is not None:
            held = tips_context.held_ids(cache.context_rules, signals)
            kept = [t for t in candidates if t.get("id") not in held]
            if kept:  # never hold back every tip
                candidates = kept
                curated_candidates = [t for t in curated_candidates if t.get("id") not in held]

        # Rotation (treatment arm): a tip already picked twice waits while any
        # other tip is eligible. It follows the Explore holdback, and the curated
        # subset follows the merged list, so a contextual match cannot bring a
        # held or capped tip back.
        if arm == tips_rotation.ARM_TREATMENT:
            candidates = tips_rotation.under_cap(candidates, _pick_counts(st, candidates))
            kept_ids = {t.get("id", "") for t in candidates}
            curated_candidates = [t for t in curated_candidates if t.get("id", "") in kept_ids]

        match = None
        if signals is not None:
            match = tips_context.best_match(curated_candidates, cache.context_rules, signals)

        # Exploration blend: with probability explore_ratio, pick uniformly at
        # random from the general pool; otherwise use the weighted-random
        # newer-biased pick. The general pool prefers the curated actionable
        # tips and falls back to the doc-scan catalog when none are eligible.
        explore_ratio = cfg.dashboard.tips_explore_ratio
        rng = random.Random()
        tip: dict | None = None  # type: ignore[type-arg]
        if match is not None:
            tip = _select_tip(
                match[0], cache.catalog, recency_decay=recency_decay, pick_weights=cache.weights
            )
        elif arm == tips_rotation.ARM_TREATMENT:
            # Unseen tips first, best first-showing click rate first; no random blend.
            tip = tips_rotation.pick_unseen_first(
                candidates, _pick_counts(st, candidates), rng, curated_ids
            )
        elif rng.random() < explore_ratio:
            explore_pool = curated_candidates or [
                t
                for t in _fallback_tips(cache.catalog, st)
                if _is_eligible(t, st, now, snooze_hours)
            ]
            if explore_pool and cache.weights:
                tip = rng.choices(
                    explore_pool, weights=_relative_weights(explore_pool, cache.weights)
                )[0]
            elif explore_pool:
                tip = rng.choice(explore_pool)
            else:
                tip = _select_tip(
                    candidates,
                    cache.catalog,
                    recency_decay=recency_decay,
                    pick_weights=cache.weights,
                )
        else:
            # Exploit: weighted-random newer-biased across the merged pool
            tip = _select_tip(
                candidates, cache.catalog, recency_decay=recency_decay, pick_weights=cache.weights
            )
        if not tip:
            return web.json_response({"tip": None, "glow": False})

        # Defense-in-depth: redact at point of serving
        tip = _redact_tips([tip])[0]

        # Persist as offered (do NOT set last_shown_ts — that happens on feedback)
        tip_id = tip.get("id", "")
        if tip_id:
            st.offered = tip
            st.shown[_scoped(st, tip_id)] = st.shown.get(_scoped(st, tip_id), 0) + 1
            await loop.run_in_executor(None, _save_state, st)
            record_context_pick(cache, tip_id, signals is not None, match)

    return web.json_response({"tip": tip, "glow": True, "doc_link_urls": True})


async def api_tips_status(request: web.Request) -> web.Response:
    """GET /api/tips/status — read-only tips availability state.

    Returns JSON: {"enabled_config": <bool>, "opted_out": <bool>, "cadence_hours": <float>}
    - enabled_config: instance-level ``tips_enabled`` config flag.
    - opted_out: per-instance opt-out flag (KiroCrew is a single-owner
      personal gateway; tips state is instance-wide by design) (optout/optin
      feedback actions). Lets the settings UI render the current state.
    - cadence_hours: configured ``tips_cadence_hours`` — lets the client derive
      its polling gate as min(20min, cadence) so sub-20-minute cadence configs
      take effect while the default posture keeps the 20-minute UI floor.
    """
    state: DashboardState = request.app["state"]

    loop = asyncio.get_running_loop()
    cfg = await loop.run_in_executor(None, KiroCrewConfig.load)

    cache = await get_tips_cache(state)
    return web.json_response(
        {
            "enabled_config": bool(cfg.dashboard.tips_enabled),
            "opted_out": bool(cache.state.opted_out),
            "cadence_hours": float(cfg.dashboard.tips_cadence_hours),
        }
    )


async def api_tips_all(request: web.Request) -> web.Response:
    """GET /api/tips/all — every curated tip of the active pool, for Settings to list.

    Read-only: it records no feedback and ignores dismissals, snoozes and the
    opt-out, so a tip the user dismissed can be found again. Empty when
    ``tips_enabled`` is off.
    """
    loop = asyncio.get_running_loop()
    cfg = await loop.run_in_executor(None, KiroCrewConfig.load)
    if not cfg.dashboard.tips_enabled:
        return web.json_response({"tips": []})
    cache = await get_tips_cache(request.app["state"])
    return web.json_response({"tips": _redact_tips(cache.curated)})


async def api_tips_exploratory(request: web.Request) -> web.Response:
    """GET /api/tips/exploratory — the exploratory tips the thinking row may show.

    Returns ``{"tips": [{id, body, requires, shortcut?}]}``: the active pool's exploratory
    bank minus the tips this user dismissed. Empty when ``tips_enabled`` is off,
    the user opted out of tips, the saved state could not be read, or an
    edition pool without an exploratory bank is active. An edition pool serves
    its own bank, never the public one. Read-only: showing a
    tip is reported through ``/api/tips/feedback``. With ``tips_contextual`` on,
    the answer also says ``contextual: true`` and a tip the context map prefers
    while the user types carries ``when: ["turn_draft"]``.
    """
    loop = asyncio.get_running_loop()
    cfg = await loop.run_in_executor(None, KiroCrewConfig.load)
    if not cfg.dashboard.tips_enabled:
        return web.json_response({"tips": []})
    cache = await get_tips_cache(request.app["state"])
    # Under the feedback lock: a dismissal is in ``st.dismissed`` before it is
    # saved, so a read waits until it is saved or rolled back.
    async with cache._lock:
        st = cache.state
        if st.opted_out or st.load_failed:
            return web.json_response({"tips": []})
        tips = [
            {k: t[k] for k in ("id", "body", "requires", "shortcut") if k in t}
            for t in cache.exploratory
            if _scoped(st, str(t["id"])) not in st.dismissed
        ]
    if cfg.dashboard.tips_contextual is True:
        # Which tips the row may prefer when the composer holds a draft. The
        # browser only checks whether the draft is empty. ``contextual`` says the
        # setting is on even once every marked tip is dismissed.
        for t in tips:
            when = tips_context.thinking_when(cache.context_rules, str(t["id"]))
            if when:
                t["when"] = when
        return web.json_response({"tips": tips, "contextual": True})
    return web.json_response({"tips": tips})


# Cap on the `id` a feedback call may name. Tip ids are catalog- or
# curated-authored slugs; the bound exists so an unbounded client string is
# never carried into the persisted dismissal state.
_TIP_ID_MAX_CHARS = 100


async def api_tips_feedback(request: web.Request) -> web.Response:
    """POST /api/tips/feedback — record user feedback on a tip.

    Body: {"id": "tip-id", "action": "shown|ack|dismiss|snooze|helpful|expanded|optout|optin"}
    - shown: tip was actually displayed — start the cadence gate and clear the
      outstanding offered tip WITHOUT dismissing it (stays eligible for future
      weighted-random re-selection). Prevents the same offered tip from being
      re-served every turn to passive users who never click ✕.
    - ack / dismiss: permanent dismiss (add to acknowledged list)
    - snooze: temporarily hide (eligible again after snooze_hours)
    - helpful: engagement signal (no state change beyond logging)
    - expanded: the user opened the tip card from its pill (counter only, no state change)
    - optout: disable tips entirely
    - optin: re-enable tips

    ack/snooze also update last_shown_ts (cadence gate resets).

    An optional ``pick`` (``context`` / ``rotation``) comes from the Thinking row
    and says how it chose its tip; anything else is ignored.

    An exploratory tip (``/api/tips/exploratory``) touches neither the cadence
    nor the offered tip: ack/dismiss only add it to the dismissed list.
    """
    state: DashboardState = request.app["state"]
    cache = await get_tips_cache(state)
    st = cache.state

    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "body_not_object"},
            status=400,
        )

    tip_id = body.get("id", "")
    action = body.get("action", "")
    if not isinstance(tip_id, str) or not isinstance(action, str):
        return web.json_response(
            {"error": "id and action must be strings", "code": "invalid_field_type"},
            status=400,
        )
    # Split from the isinstance check above: a client fixes an oversized id by
    # sending a shorter one, and a wrong type by sending a different type. A
    # `code` is API surface that cannot be narrowed later, so the two refusals
    # must not share one.
    if len(tip_id) > _TIP_ID_MAX_CHARS:
        return web.json_response(
            {
                "error": f"id exceeds {_TIP_ID_MAX_CHARS} characters",
                "code": "tip_id_too_long",
            },
            status=400,
        )

    valid_actions = (
        "shown",
        "ack",
        "dismiss",
        "snooze",
        "helpful",
        "expanded",
        "optout",
        "optin",
    )
    if action not in valid_actions:
        return web.json_response({"error": "invalid action", "code": "invalid_action"}, status=400)

    if st.load_failed:
        # The saved state could not be read, so this action cannot be saved
        # without replacing it. Say so rather than answer ok for a dropped
        # dismissal or opt-out; the next request reads the file again.
        return web.json_response(
            {"error": "tips state could not be read; try again", "code": "tips_state_unreadable"},
            status=503,
        )

    now = time.time()

    # A pick only counts with the setting on; with it off the browser sends none,
    # so one that arrives anyway reads ``other``. The config is read only then.
    client_pick = body.get("pick")
    if client_pick in ("context", "rotation"):
        cfg = await asyncio.get_running_loop().run_in_executor(None, KiroCrewConfig.load)
        if cfg.dashboard.tips_contextual is not True:
            client_pick = None

    # A card tip's reaction from an install in the rotation's holdout arm reads
    # ``pick=holdout``. The arm comes from the install id, so the label survives a
    # gateway restart between the pick and the reaction.
    reaction_arm = tips_rotation.ARM_OTHER
    if tip_id and action not in ("optout", "optin"):
        reaction_arm = await asyncio.get_running_loop().run_in_executor(
            None, tips_rotation.feedback_arm
        )

    async with cache._lock:
        # Labelled BEFORE the action mutates state: "shown" and "ack" clear the
        # offered tip, which is one of the places the doc is read from.
        tip_source, tip_doc = tip_metric_labels(cache, st, tip_id)
        tip_pick = tip_metric_pick(cache, tip_source, tip_id, client_pick)
        if tip_source == "exploratory":
            reaction_arm = tips_rotation.ARM_OTHER
        elif reaction_arm == tips_rotation.ARM_HOLDOUT and tip_pick != "context":
            tip_pick = "holdout"
        # An exploratory dismissal that could not be saved is taken back out,
        # so the route never serves state the file does not hold.
        unsaved_dismissal: str | None = None
        if tip_id and any(t.get("id") == tip_id for t in cache.exploratory):
            # An exploratory tip lives on the thinking row, outside the tip
            # card's cadence and offered slot: a dismissal (or ack) only adds
            # it to the shared dismissed list, and every other action is a
            # counter event alone, so it never delays or clears a card tip.
            if action in ("ack", "dismiss") and _scoped(st, tip_id) not in st.dismissed:
                unsaved_dismissal = _scoped(st, tip_id)
                st.dismissed.append(unsaved_dismissal)
        elif action == "shown":
            # Display-time signal: start cadence + release the offered slot, but
            # keep the tip eligible (NOT dismissed) for future re-selection.
            # Record the id -> doc mapping first: offered is cleared here and the
            # pool may regenerate before dismissal.
            if isinstance(st.offered, dict) and st.offered.get("id") == tip_id:
                doc_val = st.offered.get("doc", "")
                if isinstance(doc_val, str) and doc_val:
                    st.shown_docs[tip_id] = doc_val
                    while len(st.shown_docs) > 32:
                        st.shown_docs.pop(next(iter(st.shown_docs)))
            st.last_shown_ts = now
            st.offered = None
        elif action in ("ack", "dismiss"):
            if tip_id and _scoped(st, tip_id) not in st.dismissed:
                st.dismissed.append(_scoped(st, tip_id))
            # Also record the catalog doc (stable feature identity): LLM
            # regeneration invents fresh ids, so id-only dismissal would let
            # the same feature resurface.
            if tip_id:
                doc = ""
                if isinstance(st.offered, dict) and st.offered.get("id") == tip_id:
                    doc = st.offered.get("doc", "")
                else:
                    for t in st.tips:
                        if isinstance(t, dict) and t.get("id") == tip_id:
                            doc = t.get("doc", "")
                            break
                if not doc:
                    doc = st.shown_docs.get(tip_id, "")
                if not doc:
                    # Catalog-fallback tips carry the catalog-derived id
                    # ("X.md" -> "X-tip") but may be gone from offered (cleared
                    # by "shown") and absent from st.tips —
                    # reverse-map through the catalog itself.
                    for entry in cache.catalog:
                        if entry.doc.replace(".md", "-tip") == tip_id:
                            doc = entry.doc
                            break
                if doc and _scoped(st, doc) not in st.dismissed_docs:
                    st.dismissed_docs.append(_scoped(st, doc))
            st.last_shown_ts = now
            st.offered = None
        elif action == "snooze":
            if tip_id:
                st.snoozed[_scoped(st, tip_id)] = now
                doc = ""
                if isinstance(st.offered, dict) and st.offered.get("id") == tip_id:
                    doc = st.offered.get("doc", "")
                else:
                    for t in st.tips:
                        if isinstance(t, dict) and t.get("id") == tip_id:
                            doc = t.get("doc", "")
                            break
                if not doc:
                    doc = st.shown_docs.get(tip_id, "")
                if not doc:
                    for entry in cache.catalog:
                        if entry.doc.replace(".md", "-tip") == tip_id:
                            doc = entry.doc
                            break
                if isinstance(doc, str) and doc:
                    st.snoozed_docs[_scoped(st, doc)] = now
            st.last_shown_ts = now
            st.offered = None
        elif action in ("helpful", "expanded"):
            pass
        elif action == "optout":
            st.opted_out = True
            st.offered = None
        elif action == "optin":
            st.opted_out = False

        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, _save_state, st)
        except BaseException:
            if unsaved_dismissal is not None:
                st.dismissed.remove(unsaved_dismissal)
            raise
    record_tip_feedback_metric(
        action, tip_source, tip_doc, tip_id, cache.metric_tip_ids, tip_pick, reaction_arm
    )
    if tip_source == "exploratory" and action == "shown" and tip_pick != "other":
        tips_context.note_thinking_pick(tip_pick)
    return web.json_response({"ok": True})
