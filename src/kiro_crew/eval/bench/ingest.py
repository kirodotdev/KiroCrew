"""Load a benchmark corpus into a real ``VectorMemoryStore``.

This is the seam where the benchmark stops being a dataset and starts being a
measurement of Kiro Crew. Everything here is deliberate about one thing: the store
under test is the production store, unmodified, with production defaults, and
every knob that could move a score is an explicit recorded field rather than a
hidden default. Memory-benchmark numbers are dominated by answer model, judge and
*ingestion granularity*; a harness that leaves granularity implicit produces a
number nobody can reproduce or compare.

Three properties of the real store shape this module, and each one is a trap that
would silently corrupt a score if ignored.

**1. The embedder loads in the background and returns ``None`` until resident.**
``make_sync_embed_fn`` waits at most ``_COLD_LOAD_WAIT_SECS`` for a cold load
(embeddings_llama.py) and returns ``None`` if the model is still not resident. A harness
that starts writing immediately could store
rows with NULL embeddings, degrade ``search_episodic`` to its FTS5 ``LIKE``
keyword fallback, and report a "retrieval score" that measured substring matching.
:func:`prepare_embedder` therefore blocks on ``wait_ready`` and refuses to ingest
without a working vector, rather than proceeding into a meaningless run.

**2. Retrieval scoring applies a recency decay of ``exp(-0.03 * days_old)``.**
This interacts violently with dated corpora. LoCoMo's sessions are stamped in
2023; backdated literally, ``days_old`` is ~1100 and the decay factor is ~4e-15 —
every score underflows toward zero and ranking collapses into float noise. Worse,
sessions *within* one LoCoMo conversation are months apart, so even without
underflow a 300-day-older session carries a 1.2e-4 relative penalty that dwarfs
any cosine difference: retrieval degenerates into "return the newest session".
That is a real property of the store, not a bug in the benchmark, so it is
surfaced rather than hidden — see :class:`Timeline` for the three modes and what
each one is good for.

**3. Dedup at cosine 0.88 can delete gold turns.** LoCoMo is full of near-identical
pleasantries ("Hey! Good to see you!"). The store tombstones near-duplicates, and
some of those are evidence turns for some question. Measuring with dedup ON is the
faithful choice — it is what a real user's memory does — but it puts a ceiling on
achievable recall that has nothing to do with ranking quality. So every dropped
fragment is counted and reported: an unreachable ceiling that is visible is a
finding, an unreachable ceiling that is silent is a wrong number.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Literal

from kiro_crew import vector_memory

# `_EPISODIC_TEXT_MAX` imported rather than restated: the refusal below has to
# track the store's actual limit, and a duplicated constant would drift.
from kiro_crew.vector_memory import (
    _EPISODIC_TEXT_MAX,
    VectorMemoryStore,
    _contains_injection,
)

from .corpus import BenchInstance, BenchSession, BenchTurn
from .errors import BenchRefusal

logger = logging.getLogger(__name__)

EmbedFn = Callable[[str], "list[float] | None"]

Granularity = Literal["turn", "session"]
Timeline = Literal["now", "anchored", "literal"]

#: How much wall clock the embedder may take to become resident before we give up.
#: Generous because the first run on a fresh host downloads the model.
DEFAULT_EMBED_TIMEOUT_S = 900.0


@dataclass(frozen=True)
class IngestConfig:
    """Every input that can move a score, in one recordable object.

    ``granularity`` — ``"turn"`` writes one episodic fragment per utterance,
    ``"session"`` writes one per session (the whole transcript concatenated).
    Turn-level is the default because it is the only granularity at which
    turn-level recall means anything, and because it is the harder, more honest
    retrieval task: the store must find one utterance among thousands rather than
    one document among forty. Note that NEITHER matches what production
    consolidation writes — production writes LLM-summarized fragments.

    ``timeline`` — see the module docstring. ``"anchored"`` preserves the corpus's
    relative time structure while placing its most recent session at "now", which
    exercises the decay term the way a real user's memory would without the
    absolute-age underflow that ``"literal"`` produces on a 2023 corpus.
    ``"now"`` flattens every fragment to the same instant, making the decay factor
    a constant and thereby isolating pure semantic ranking — the right mode for
    attributing a retrieval change to embedding/ranking rather than to recency.

    ``dedup_threshold`` defaults to the store's own production value. It is
    exposed, not hidden, because dedup can silently eat gold turns. Two caveats
    that took a real run to establish, and that bound what raising it can buy you:

    * ``write_episodic`` *also* rejects any text whose lowercased first 80
      characters already exist (``LOWER(SUBSTR(text, 1, 80))``), unconditionally
      and without consulting this threshold at all. Byte-identical fragments are
      therefore always dropped, at any threshold.
    * the cosine near-duplicate check is gated on a live FAISS index
      (``self._faiss_index.ntotal > 0``), so on a host where ``faiss`` is not
      importable this threshold is **inert in both directions** — near-duplicates
      are never rejected, and raising it changes nothing.

    So raising it above 1.0 disables *near*-duplicate rejection only, and only
    where FAISS is present.

    ``speaker_prefix`` — LoCoMo's speaker is a person's name and many of its
    questions are about *who* said or did something, so dropping the attribution
    would make a whole category unanswerable for reasons unrelated to memory.
    """

    granularity: Granularity = "turn"
    timeline: Timeline = "anchored"
    dedup_threshold: float = 0.88
    episodic_max: int = 10_000
    importance: float = 0.5
    speaker_prefix: bool = True
    embed_timeout_s: float = DEFAULT_EMBED_TIMEOUT_S

    def describe(self) -> dict[str, object]:
        return {
            "granularity": self.granularity,
            "timeline": self.timeline,
            "dedup_threshold": self.dedup_threshold,
            "episodic_max": self.episodic_max,
            "importance": self.importance,
            "speaker_prefix": self.speaker_prefix,
        }


@dataclass
class IngestReport:
    """What actually landed, including what did not.

    ``dropped_fragments`` is the count the store refused or later removed — dedup
    collisions, a longer near-duplicate merged over it, or the capacity cap.
    ``dropped_gold`` is the subset that some scored query
    (``BenchQuery.scorable_retrieval``) needed, by turn id, or by session id for a
    gold session with no gold turn; that is the number that actually
    bounds achievable recall. Reporting only the first
    would understate the damage; reporting neither would make an unreachable
    ceiling look like a ranking failure.
    """

    instance_id: str
    attempted: int = 0
    written: int = 0
    dropped_fragments: int = 0
    dropped_gold: tuple[str, ...] = field(default_factory=tuple)
    null_embeddings: int = 0
    #: Fragments the store's prompt-injection screen refused. Counted apart from
    #: `dropped_fragments` because the remedy differs: dedup and the capacity cap
    #: are tunable, this one is a content property of the corpus.
    injection_rejected: int = 0
    backdated: int = 0
    unparsed_timestamps: int = 0
    decay_span_days: int = 0

    @property
    def recall_ceiling_note(self) -> str:
        if not self.dropped_gold:
            return ""
        return (
            f"{len(self.dropped_gold)} gold fragment(s) were refused at ingest "
            "(dedup or capacity), so recall for the affected queries cannot reach "
            "1.0 regardless of ranking quality"
        )


class IngestError(BenchRefusal):
    """Raised instead of producing a number that would be meaningless."""


# ── Embedder readiness ───────────────────────────────────────────────────────


def search_backend() -> str:
    """Which ``search_episodic`` path this environment will take.

    Recorded in every report because the store has three ranking backends chosen
    by which optional dependencies are importable — exact FAISS inner product,
    a stdlib cosine scan, or an FTS5 ``LIKE`` keyword match. The third is not a
    vector search at all and orders by ``created_at DESC``. Two hosts can
    therefore produce different numbers from identical code and data, so an A/B
    is only valid when both arms report the same backend.
    """
    if vector_memory._HAS_FAISS and vector_memory._HAS_NUMPY:
        return "faiss"
    if vector_memory._HAS_NUMPY:
        return "sqlite_cosine"
    return "sqlite_cosine_pure_python"


def prepare_embedder(*, timeout_s: float = DEFAULT_EMBED_TIMEOUT_S) -> EmbedFn:
    """Return a working embed function, or raise.

    The probe is the point: ``make_sync_embed_fn`` hands back a callable that
    returns ``None`` while the model loads in the background, and a ``None``
    embedding is written as a NULL row that is keyword-searchable but not
    semantically searchable. Rather than let that degrade a run into an
    unannounced substring benchmark, wait for residency and then confirm with a
    real call.
    """
    from kiro_crew.embeddings import get_shared_embedder, make_sync_embed_fn

    embedder = get_shared_embedder()
    waiter = getattr(embedder, "wait_ready", None)
    if callable(waiter):
        waiter(timeout=timeout_s)

    embed_fn = make_sync_embed_fn()
    probe = embed_fn("benchmark embedder readiness probe")
    if not probe:
        raise IngestError(
            "the embedding model is not resident, so every fragment would be "
            "stored with a NULL embedding and search_episodic would silently "
            "fall back to FTS5 keyword LIKE matching. That measures substring "
            "overlap, not memory retrieval.\n"
            f"Waited {timeout_s:.0f}s for the model. Check that the embedding "
            "model file is present (kirocrew doctor) before benchmarking."
        )
    return embed_fn


# ── Timestamp handling ───────────────────────────────────────────────────────

# LongMemEval: "2023/04/10 (Mon) 23:07"   LoCoMo: "1:56 pm on 8 May, 2023"
_LME_TS = re.compile(r"^(\d{4})/(\d{2})/(\d{2})\s+\([A-Za-z]{3}\)\s+(\d{1,2}):(\d{2})")
_LOCOMO_TS = re.compile(
    r"^(\d{1,2}):(\d{2})\s*(am|pm)\s+on\s+(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})", re.I
)
_MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        (
            "January February March April May June July "
            "August September October November December"
        ).split(),
        start=1,
    )
}


def parse_timestamp(raw: str) -> datetime | None:
    """Parse either dataset's format into an aware UTC datetime, else ``None``.

    Returns ``None`` rather than raising or guessing: an unparsed timestamp is
    counted in the report so a corpus whose dates the harness cannot read shows up
    as a visible gap instead of a silent flattening to "now" that would quietly
    neutralize the decay term for part of the haystack.
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    m = _LME_TS.match(raw)
    if m:
        year, month_num, day, hour24, minute = (int(g) for g in m.groups())
        try:
            return datetime(year, month_num, day, hour24, minute, tzinfo=timezone.utc)
        except ValueError:
            return None
    m = _LOCOMO_TS.match(raw)
    if m:
        h12, mins, ampm, dom, mon, yr = m.groups()
        month = _MONTHS.get(mon.lower())
        if month is None:
            return None
        hour = int(h12) % 12 + (12 if ampm.lower() == "pm" else 0)
        try:
            return datetime(int(yr), month, int(dom), hour, int(mins), tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _session_times(inst: BenchInstance, timeline: Timeline) -> tuple[dict[str, datetime], int, int]:
    """Map session id -> the ``created_at`` its fragments should carry.

    Returns the mapping plus (unparsed count, decay span in days). In
    ``"anchored"`` mode the newest parsed session is shifted to now and every
    other session keeps its true offset behind it, which is what preserves the
    relative decay structure without the absolute-age underflow.
    """
    now = datetime.now(tz=timezone.utc)
    if timeline == "now":
        return ({s.session_id: now for s in inst.sessions}, 0, 0)

    parsed: dict[str, datetime] = {}
    unparsed = 0
    for s in inst.sessions:
        ts = parse_timestamp(s.timestamp)
        if ts is None:
            unparsed += 1
        else:
            parsed[s.session_id] = ts

    if not parsed:
        return ({s.session_id: now for s in inst.sessions}, unparsed, 0)

    newest = max(parsed.values())
    oldest = min(parsed.values())
    span_days = max(0, (newest - oldest).days)
    shift = (now - newest) if timeline == "anchored" else timedelta(0)

    out: dict[str, datetime] = {}
    for s in inst.sessions:
        base = parsed.get(s.session_id)
        # An unparsed session is placed at the corpus's newest point rather than
        # at "now": inventing a fresher timestamp than the rest of the haystack
        # would hand it an unearned decay advantage over everything real.
        out[s.session_id] = (base + shift) if base is not None else (newest + shift)
    return out, unparsed, span_days


# ── Fragment construction ────────────────────────────────────────────────────


def fragment_text(turn: BenchTurn, *, speaker_prefix: bool) -> str:
    if speaker_prefix and turn.speaker:
        return f"{turn.speaker}: {turn.text}"
    return turn.text


def _session_fragment(turns: tuple[BenchTurn, ...], *, speaker_prefix: bool) -> str:
    return "\n".join(fragment_text(t, speaker_prefix=speaker_prefix) for t in turns)


def _ingest_units(session: BenchSession, cfg: IngestConfig) -> list[tuple[str, str]]:
    """The ``(unit_id, text)`` pairs one session contributes at *cfg*'s granularity.

    ``"session"`` yields exactly one pair keyed on the SESSION id — which is why
    :attr:`IngestedInstance.turn_attribution` goes false in that mode; ``"turn"``
    yields one pair per utterance, keyed on the turn id.
    """
    if cfg.granularity == "session":
        return [
            (
                session.session_id,
                _session_fragment(session.turns, speaker_prefix=cfg.speaker_prefix),
            )
        ]
    return [
        (t.turn_id, fragment_text(t, speaker_prefix=cfg.speaker_prefix))
        for t in session.turns
    ]


def _gold_in_unit(
    unit_id: str, session: BenchSession, gold_turns: set[str], cfg: IngestConfig
) -> list[str]:
    """The gold turn ids a dropped ``(unit_id, text)`` pair takes with it.

    `gold_turns` holds TURN ids. In session mode `unit_id` is a session id, so
    testing it directly would never match and the report would claim no gold
    evidence was dropped no matter what actually happened. Dropping a session
    fragment loses every gold turn inside that session, so those are what count.
    """
    if cfg.granularity == "session":
        return [t.turn_id for t in session.turns if t.turn_id in gold_turns]
    return [unit_id] if unit_id in gold_turns else []


# ── Ingest ───────────────────────────────────────────────────────────────────


@dataclass
class IngestedInstance:
    """A loaded store plus the maps needed to score its retrieval results.

    ``text_to_turn`` is how a search hit is attributed back to a turn id.
    Deliberately keyed on the fragment text rather than on the store's row id or
    on a tag, for two reasons: ``write_episodic`` returns only a bool so the row
    id is not obtainable, and putting ids in ``tags`` would make them visible to
    the FTS5 fallback's ``tags LIKE`` clause — a label channel in the very field
    the ranker reads. ``conversation_id`` carries the session id because that
    field is returned by search and is not searched by any backend.
    """

    instance: BenchInstance
    store: VectorMemoryStore
    report: IngestReport
    text_to_turn: dict[str, str]
    # False under ``granularity="session"``: the ingested unit is a whole session,
    # so a hit can only be attributed back to a SESSION id. Publishing turn-level
    # recall in that mode would compare session ids against gold turn ids -- an
    # arithmetically computable number over two different id spaces. The flag lets
    # the metric layer omit the turn block instead of reporting a false zero.
    turn_attribution: bool = True

    def close(self) -> None:
        self.store.close()


def ingest_instance(
    inst: BenchInstance,
    *,
    db_path: Path,
    embed_fn: EmbedFn,
    config: IngestConfig | None = None,
) -> IngestedInstance:
    """Write one instance's haystack into its own store.

    One instance, one store — never a shared one. ``longmemeval_s`` carries ~40
    sessions across 500 instances; merged into a single store that overruns
    ``episodic_max`` (10 000) and the cap starts tombstoning by ``importance ASC,
    created_at ASC``, deleting the oldest evidence first. The measurement would
    then be reporting the eviction policy, not retrieval.
    """
    cfg = config or IngestConfig()
    report = IngestReport(instance_id=inst.instance_id)

    # The store's width must come from the vector the embedder actually produces,
    # never from a constant. `VectorMemoryStore` defaults `embedding_dim` to 1024
    # and gates every write on it, so a custom model -- `KIROCREW_EMBED_MODEL_PATH`
    # runs one, and the width can be adopted from the model file -- would have every
    # vector rejected on width, or crash the first FAISS add.
    #
    # Probed from the callable rather than read off the shared embedder because
    # `embed_fn` is also passed in directly (the toy embedder, and every test), so
    # the vector is the only source of truth that covers all callers.
    width_probe = embed_fn("benchmark embedding width probe")
    if width_probe is None:
        raise IngestError(
            "the embedder returned no vector for the width probe, so the store's "
            "embedding width could not be determined. Every fragment would then be "
            "checked against a guessed width."
        )
    store = VectorMemoryStore(
        db_path=db_path,
        dedup_threshold=cfg.dedup_threshold,
        episodic_max=cfg.episodic_max,
        embedding_dim=len(width_probe),
    )
    store.init()
    # Everything below owns an OPEN store, and this function raises on purpose
    # (a NULL embedding must refuse rather than measure keyword overlap). An
    # unwound store leaves the sqlite file open, and on Windows the caller's
    # TemporaryDirectory cleanup then raises on it and MASKS the refusal -- the
    # diagnostic vanishes behind an unrelated error. Ownership transfers to the
    # caller only on the successful return; every other exit closes it here.
    try:
        store.embed_fn = embed_fn  # type: ignore[attr-defined]  # the wiring production uses

        times, unparsed, span = _session_times(inst, cfg.timeline)
        report.unparsed_timestamps = unparsed
        # `"now"` short-circuits before parsing, so `_session_times` already
        # reports a zero span for it.
        report.decay_span_days = span

        # Only the gold of queries retrieval scores: an unanswerable query carries
        # evidence (LoCoMo's adversarial items) but is never scored, so a refused turn
        # only it names bounds no recall the report publishes. `corpus_has_distractors`
        # applies the same predicate.
        scored = [q for q in inst.queries if q.scorable_retrieval]
        gold_turns = {tid for q in scored for tid in q.gold_turn_ids}
        gold_sessions = {sid for q in scored for sid in q.gold_session_ids}
        text_to_turn: dict[str, str] = {}
        dropped_gold: list[str] = []
        written_units: dict[str, tuple[str, BenchSession]] = {}
        attempted_sessions: set[str] = set()

        def unwrite(stored_text: str) -> None:
            """Move a counted write the store does not hold over to dropped."""
            unit_id, session = written_units.pop(stored_text)
            del text_to_turn[stored_text]
            report.written -= 1
            report.dropped_fragments += 1
            dropped_gold.extend(_gold_in_unit(unit_id, session, gold_turns, cfg))

        for session in inst.sessions:
            for unit_id, text in _ingest_units(session, cfg):
                if not text.strip():
                    continue
                report.attempted += 1
                attempted_sessions.add(session.session_id)
                if len(text) > _EPISODIC_TEXT_MAX:
                    # Systematic, not incidental: the ingest strategy is producing text
                    # of a shape this store cannot hold, so the haystack would not be
                    # the corpus. MEASURED on LoCoMo: `--granularity session` puts 249
                    # of 272 fragments (91.5%) over this limit, while turn granularity
                    # puts 0 of 5882 over it. A run that continued would publish recall
                    # over the 8.5% that happened to fit.
                    #
                    # UNDERSIZED text is deliberately not refused: two LoCoMo turns fall
                    # below the store's floor, and those are counted in
                    # `dropped_fragments`, named in `dropped_gold`, and already carry a
                    # report warning that recall cannot reach 1.0 for the affected
                    # queries. That is a data property, reported honestly; refusing the
                    # whole run over 0.03% of the corpus would buy no extra honesty.
                    raise IngestError(
                        f"fragment of {len(text)} characters exceeds the store's "
                        f"{_EPISODIC_TEXT_MAX}-character limit, so `write_episodic` "
                        "would reject it and the haystack would be missing this unit.\n"
                        "Measured on LoCoMo: 91.5% of SESSION fragments exceed the "
                        "limit while turn fragments do not, so `--granularity session` "
                        "is not measurable against this store. Use the default turn "
                        "granularity, or raise the store's limit."
                    )
                # A text collision means two fragments are byte-identical, so the
                # store's dedup would have collapsed them anyway; attributing a hit to
                # either is equally defensible, but silently overwriting the mapping
                # would make turn-level recall depend on iteration order. Keep the
                # first and let the drop be counted below.
                #
                # Keyed on the text as STORED: `write_episodic` strips the text before
                # it writes, and every reader of this map looks a row up by the text
                # the store hands back, so a fragment with whitespace at either end
                # (an EventQA chunk cut at a space) is otherwise never attributed.
                stored_text = text.strip()
                first_seen = stored_text in text_to_turn
                if first_seen and not store.has_episodic_text(stored_text):
                    # The earlier fragment was merged away or capped out, so this
                    # write is a reinsertion, not a dedup collision: the earlier one
                    # is the drop, and the live row belongs to this fragment.
                    unwrite(stored_text)
                    first_seen = False
                embedding = embed_fn(text)
                # A NaN, an infinity or only zeros is stored as a NULL embedding too.
                if embedding is None or not (all(map(math.isfinite, embedding)) and any(embedding)):
                    # Empty and whitespace-only text was already skipped above, so a
                    # None here is an INFERENCE failure, not a benign empty input.
                    # Storing the row anyway leaves a NULL vector that search_episodic
                    # can only reach through the FTS5 keyword fallback, while the
                    # report still presents its recall as a semantic measurement.
                    # Counting it and carrying on would surface a warning, and a
                    # warning does not stop the headline number from being published;
                    # this harness refuses rather than annotates. `prepare_embedder`
                    # makes that trade at startup, so a mid-run failure has to make it
                    # too, or the guarantee covers only the first fragment.
                    raise IngestError(
                        "the embedder returned no vector (or one with a NaN, an infinity "
                        "or only zeros) for a non-empty fragment "
                        f"after readiness was confirmed ({report.attempted} fragments "
                        "in). Continuing would store a NULL embedding, which is "
                        "reachable only by keyword match, and report the result as "
                        "vector retrieval."
                    )
                ok = store.write_episodic(
                    text,
                    embedding=embedding,
                    conversation_id=session.session_id,
                    tags=["bench"],
                    importance=cfg.importance,
                    source="benchmark",
                )
                if ok and not first_seen:
                    report.written += 1
                    text_to_turn[stored_text] = unit_id
                    written_units[stored_text] = (unit_id, session)
                else:
                    report.dropped_fragments += 1
                    # Classify the cause while the text is still to hand. `write_episodic` returns
                    # a bare bool, so re-applying the store's own screen is the only way to report
                    # WHY. Worth it because the alternative is attributing every refusal to dedup
                    # or the capacity cap, and the one refusal LoCoMo produces is neither.
                    if _contains_injection(text):
                        report.injection_rejected += 1
                    dropped_gold.extend(_gold_in_unit(unit_id, session, gold_turns, cfg))

        # A True write can still remove an EARLIER row: a longer near-duplicate merges
        # by tombstoning the row it matched, and the capacity cap tombstones the
        # lowest-importance, oldest row before it inserts. Neither shows in the bool,
        # so a written fragment missing from the store after the loop is counted as
        # dropped. One exact-text lookup per written fragment, once per ingest.
        for stored_text in [t for t in written_units if not store.has_episodic_text(t)]:
            unwrite(stored_text)

        # A scored query whose gold names a session but no turn (LongMemEval's
        # `answer_session_ids`) is scored by session, so a session left with no live
        # fragment is dropped gold, unless a dropped gold turn already names it.
        turn_session = {t.turn_id: s.session_id for s in inst.sessions for t in s.turns}
        accounted = {s.session_id for _, s in written_units.values()}
        accounted.update(turn_session.get(t, t) for t in dropped_gold)
        lost = (gold_sessions & attempted_sessions) - accounted
        dropped_gold.extend(s.session_id for s in inst.sessions if s.session_id in lost)

        report.dropped_gold = tuple(dropped_gold)

        if cfg.timeline != "now":
            report.backdated = _backdate(store, times, inst)

        # Only meaningful when FAISS is present; returns 0 otherwise, which is why the
        # backend is reported separately rather than inferred from this call.
        store.build_faiss_index()

        # No null-embedding warning is emitted here: the ingest loop refuses on the
        # first NULL rather than finishing a degraded run, so this point is only
        # reached when the count is zero. The field is retained on the report (always
        # 0) because it is a published key -- dropping it would change the report
        # schema and make existing baselines non-comparable for a cosmetic reason.

        return IngestedInstance(
            inst,
            store,
            report,
            text_to_turn,
            turn_attribution=cfg.granularity != "session",
        )
    except BaseException:
        # BaseException, not Exception: a KeyboardInterrupt mid-ingest leaves the
        # same open handle behind, and cleanup is not something to skip on the
        # way out.
        store.close()
        raise


def _backdate(
    store: VectorMemoryStore,
    times: dict[str, datetime],
    inst: BenchInstance,
) -> int:
    """Rewrite ``created_at`` so the decay term sees the corpus's real structure.

    Done as a direct UPDATE because ``write_episodic`` has no ``created_at``
    parameter and ``import_memory`` just delegates to it. This is the one place
    the harness reaches past the public API, and it is confined to a column the
    ranker reads but does not own semantics for. The value must be an aware ISO
    string: the search path does ``datetime.fromisoformat(row["created_at"])`` and
    subtracts it from an aware ``now``, so a naive string raises at query time.
    """
    updated = 0
    with store._db_lock:  # same lock the store's own writers take
        for session in inst.sessions:
            when = times.get(session.session_id)
            if when is None:
                continue
            cur = store.db.execute(
                "UPDATE episodic_memories SET created_at = ? "
                "WHERE conversation_id = ? AND is_deleted = 0",
                (when.isoformat(), session.session_id),
            )
            updated += cur.rowcount or 0
        store.db.commit()
        # created_at feeds the recency decay, which the store holds resident
        # between searches; reaching past the public API means invalidating it
        # here too.
        store._invalidate_episodic_scoring()
    return updated
