"""The lesson read model: stored-value codec, ranking, rendering and scope.

A lesson is a ``lesson.*`` semantic row whose value is either the mapping
``{"rule", "category", "negative", ...}`` or a legacy in-band string; the codec
below reads both without guessing. The readers here decide which rows count as
lesson population, which reach a prompt and in which tier and order, which rows
a contradiction sweep or a delete may address, and they fetch through the
store's locked helpers. The write path, ``VectorMemoryStore.write_lesson``, lives
in ``lesson_write`` and uses the same codec.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import re
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew import context_omissions, injection_receipts
from kiro_crew import memory_lesson_fold as _lesson_fold
from kiro_crew import memory_lesson_topic_index as _topic_index
from kiro_crew import memory_lesson_words as _lesson_word_rules
from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew import memory_relevance_rule as _relevance_rule
from kiro_crew import memory_rule_authority as _rule_authority
from kiro_crew import memory_usage
from kiro_crew.config.memory_sections import (
    lesson_fold_mode_from,
    lesson_topic_index_mode_from,
    relevance_rule_mode_from,
    rule_authority_order_mode_from,
)
from kiro_crew.constants import MAX_SHORT_STRING
from kiro_crew.embeddings import PRIORITY_INTERACTIVE
from kiro_crew.lesson_validation import (
    LESSON_APPLIES_ON_TOPIC,
    LESSON_APPLIES_UNSTATED,
    LESSON_APPLIES_VALUES,
    LESSON_RULES_HEADER,
    authored_lesson_applies,
    cjk_parts,
    contains_volatile_lesson_fact,
    render_lesson_tier,
    render_withheld_tier,
    split_cjk_word,
    tighter_lesson_budget,
)
from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
from kiro_crew.project_scope import (
    canonical_scope,
    project_scope_satisfied,
    scope_is_admissible,
    scope_selector_is_inadmissible,
)
from kiro_crew.vector_memory_runtime import count_cache as _count_cache
from kiro_crew.vector_memory_runtime import one_step_reads as _one_step_reads
from kiro_crew.vector_memory_runtime import text_scoring as _text_scoring
from kiro_crew.vector_memory_runtime.embedding import _RecallQuery, _RecallSpaceChanged

# A by-name copy on purpose: the keyword-ranking tests patch ``lessons._stem_one``
# apart from ``text_scoring._stem_one``.
from kiro_crew.vector_memory_runtime.text_scoring import _stem_one

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.vector_memory import LessonWriteResult, VectorMemoryStore

# The store's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.vector_memory")


# Joins a lesson's rule to its NOT-clause in a legacy single-value row, and renders
# a mapping-shaped one for display. Reads need it as well as writes: it is what
# tells "<rule>" apart from "<rule><sep><negative>" when deciding whether a bare
# re-submit would strip a clause that is already stored.
_LESSON_NEGATIVE_SEP = " — NOT: "


def _lesson_fields(decoded: object) -> tuple[str, str | None] | None:
    """Extract ``(rule, negative)`` from a mapping-shaped lesson value.

    Only the mapping shape keeps the two halves as separate fields, so a rule whose
    text contains ``_LESSON_NEGATIVE_SEP`` cannot confuse it. Returns ``None`` for any
    other shape (legacy strings are read by ``_split_stored``). A blank or non-string
    ``negative`` becomes ``None``, as in ``write_lesson``, so a round-trip compares equal.
    """
    if not isinstance(decoded, dict):
        return None
    rule = decoded.get("rule")
    if not isinstance(rule, str) or not rule.strip():
        return None
    negative = decoded.get("negative")
    if not isinstance(negative, str) or not negative.strip():
        negative = None
    else:
        negative = negative.strip()
    return rule.strip(), negative


def _lesson_scope(decoded: object) -> str | None:
    """Extract ``repo_scope`` from a lesson value, or None when unscoped.

    Only the mapping shape can carry a scope; a legacy string row reads as unscoped
    and applies everywhere. A blank or non-string value normalizes to None, as on the
    write path, so a round-trip compares equal.
    """
    if not isinstance(decoded, dict):
        return None
    scope = decoded.get("repo_scope")
    if not isinstance(scope, str) or not scope.strip():
        return None
    return scope.strip()


def _lesson_scope_unusable(decoded: object) -> bool:
    """Whether a lesson carries a ``repo_scope`` that is PRESENT but unusable.

    Absent means "applies everywhere". A present value that is not usable (a list or
    number from an imported or hand-edited row) means "meant to be scoped, but we
    cannot tell where", so the row is withheld at injection. Treating it as absent
    would fail open.
    """
    if not isinstance(decoded, dict):
        return False
    if "repo_scope" not in decoded:
        return False
    scope = decoded["repo_scope"]
    if scope is None:
        return False
    # Use the gate's own admissibility test, not a second notion of "usable": "." is
    # a non-blank string the gate refuses. A row usable here but refused there renders
    # nothing yet still counts as stored lessons, which silences the JSONL store.
    return not scope_is_admissible(scope)


def _decoded_lesson_value(row: object) -> object:
    """Decode a lesson row's stored value, answering ``None`` on anything malformed.

    The write scan's tier guard calls this per candidate row, so a raise would abort
    the whole write over one bad neighbour. "Cannot tell" reads as UNSTATED, which
    every path protects as a standing rule: wrongly protecting a finding costs a
    duplicate, while the other direction silently deletes a rule.
    """
    try:
        value = row["value_json"]  # type: ignore[index]
    except (TypeError, KeyError, IndexError):
        return None
    if not isinstance(value, str):
        return None
    decoded = decode_lesson_value(value)
    return None if decoded is UNREADABLE else decoded


def _lesson_applies(decoded: object) -> str:
    """Read a lesson's authored tier, or ``unclassified`` when it has none.

    Only the mapping shape can carry a tier; a legacy string row reads as
    unclassified. The vocabulary, and why the tier is authored rather than derived,
    live in ``lesson_validation``.
    """
    if not isinstance(decoded, dict):
        return LESSON_APPLIES_UNSTATED
    applies = decoded.get("applies")
    if not isinstance(applies, str):
        return LESSON_APPLIES_UNSTATED
    normalized = applies.strip().lower()
    return normalized if normalized in LESSON_APPLIES_VALUES else LESSON_APPLIES_UNSTATED


def _lesson_display_text(decoded: object) -> str:
    """Render a decoded lesson value as the prose that goes into the prompt.

    The legacy ``learn_add`` form is the string ``"<rule>"`` or
    ``"<rule><sep><negative>"``; ``write_lesson`` and the onboarding import store a
    mapping. Interpolating a mapping directly would put a Python ``dict`` repr into
    the prompt, so mapping rows are recomposed with the separator for display only;
    the fields stay the source of truth. Legacy strings are returned unchanged.

    An unrecognized shape yields ``""`` for the caller to skip. This runs while a
    prompt is built, where a raise costs the whole turn, so no branch trusts the
    value's type.
    """
    if isinstance(decoded, str):
        return decoded.strip()
    if isinstance(decoded, dict):
        rule = decoded.get("rule")
        if not isinstance(rule, str) or not rule.strip():
            return ""
        negative = decoded.get("negative")
        if isinstance(negative, str) and negative.strip():
            return f"{rule.strip()}{_LESSON_NEGATIVE_SEP}{negative.strip()}"
        return rule.strip()
    return ""


def _lesson_fields_for_row(decoded: object, key: str) -> tuple[str, str | None] | None:
    """Extract fields from either stored lesson shape without guessing.

    Legacy strings store the NOT-clause in-band, where a rule can itself contain the
    separator. Each boundary is tried through ``_split_stored``, which accepts one only
    when the row's key proves the prefix is the rule. A row keyed by another writer
    stays one rule, the fail-safe reading for ambiguous imports and migrations.
    """
    fields = _lesson_fields(decoded)
    if fields is not None:
        return fields
    if not isinstance(decoded, str) or not decoded.strip():
        return None
    text = decoded.strip()
    idx = text.find(_LESSON_NEGATIVE_SEP)
    while idx != -1:
        candidate = text[:idx].strip()
        if candidate:
            base, stored_clause = _split_stored(text, candidate.lower(), key)
            if base is not None and stored_clause:
                negative = text[idx + len(_LESSON_NEGATIVE_SEP) :].strip() or None
                return base, negative
        idx = text.find(_LESSON_NEGATIVE_SEP, idx + 1)
    return text, None


def _renderable_lesson_text(decoded: object, key: str) -> str:
    """Return prompt text only for a row that may count as lesson population.

    Population and rendering must reject the same malformed, withheld and volatile
    rows; otherwise a row that renders nothing can make the vector store authoritative
    and suppress valid JSONL lessons. Repository scope is applied later, because a
    valid out-of-project row still proves the store is populated.
    """
    text = _lesson_display_text(decoded)
    if not text:
        return ""
    fields = _lesson_fields_for_row(decoded, key)
    if fields is None:
        return ""
    rule, negative = fields
    if contains_volatile_lesson_fact(rule, negative):
        return ""
    if _lesson_scope_unusable(decoded):
        return ""
    return text


def _lesson_embed_text(decoded: object) -> str:
    """The text a lesson's embedding is computed FROM, matching write_lesson.

    The write path embeds the bare ``rule`` (never the NOT-clause), so every vector
    compared for similarity must come from the same input: a mapping row's ``rule``.
    A legacy string row cannot be split reliably, so it embeds the stored text as-is.
    """
    if isinstance(decoded, dict):
        fields = _lesson_fields(decoded)
        if fields is not None:
            return fields[0]
    return _lesson_display_text(decoded)


def _split_stored(existing_val: str, rule_norm: str, existing_key: str) -> tuple[str | None, bool]:
    """Split a stored lesson value against a normalized rule.

    Returns ``(base, stored_clause)``: the stored spelling of the rule, and whether
    a NOT-clause follows it. ``(None, False)`` means this row is not that rule.

    The separator is stored in-band and unescaped, so ``A — NOT: B`` is either rule
    ``A`` with clause ``B`` or a bare rule containing the separator; text parsing
    cannot tell, and a wrong guess drops a clause or overwrites an unrelated rule.
    The key settles it: it is ``md5(rule)`` in the stored casing, so a prefix is the
    rule only when it hashes to this row's key. That is exact, so every separator
    boundary can be tried safely.

    Rows keyed another way (the onboarding import's sha256, legacy migrations) match
    only on the whole value, so a case-variant re-submit onto an existing clause does
    not enrich: a missed enrichment, never an overwrite.

    Case-insensitivity is ``lower()``, not ``casefold()``: ß-to-ss would conflate
    "Maße" with "Masse" and return the wrong row's spelling as ``base``.
    """
    from kiro_crew import vector_memory  # circular import: the key digest stays in the facade

    stripped = existing_val.strip()
    if stripped.lower() == rule_norm:
        return stripped, False  # the whole value is the rule; no clause
    slug = existing_key.split(".", 1)[-1]
    idx = stripped.find(_LESSON_NEGATIVE_SEP)
    while idx != -1:
        prefix = stripped[:idx].strip()
        # Compare whole prefixes, never a slice at len(rule_norm): lower() can still
        # CHANGE length ("İ" -> "i" + combining dot), so a length-based slice cuts in
        # the wrong place for exactly the case-variant inputs this serves.
        if prefix.lower() == rule_norm and vector_memory._lesson_slug(prefix) == slug:
            return prefix, True  # the key confirms prefix IS the rule
        idx = stripped.find(_LESSON_NEGATIVE_SEP, idx + 1)
    return None, False


def _lesson_row_text(row: dict) -> str | None:
    """The row's value as lesson TEXT, or None when it has no lesson shape.

    set_semantic accepts any object, so an import or legacy migration can leave a
    list or a rule-less dict under a lesson.* key; str() would make the dedup scan
    compare against a Python repr, so such rows are skipped.

    Mapping rows render through _lesson_embed_text (the rule only), so dedup compares
    rules on the same basis as embedding similarity: the NOT-clause qualifies a rule
    but does not change its identity.
    """
    text = _lesson_embed_text(json.loads(row["value_json"]))
    return text or None


def _lesson_row_report_text(row: dict) -> str | None:
    """The row's value as the text a SUPERSEDE REPORT must name.

    Not ``_lesson_row_text``, which strips the NOT-clause for comparison. A report
    must keep it: the clause often carries the sharpest guidance, and the row is a
    tombstone, so there is nowhere else to read it from. ``_lesson_display_text`` is
    what the prompt and ``learn list`` use, so a restored rule reads as stored.
    """
    text = _lesson_display_text(json.loads(row["value_json"]))
    return text or None


@dataclass(frozen=True)
class ExactRuleMatch:
    """Pass 1's verdict when a stored row in the submission's scope IS its rule.

    ``result`` is set when the call ends here (a no-op re-submit, a kept stored
    NOT-clause, or an enrichment the store refuses). Otherwise ``key`` and
    ``value`` are the enrichment to write under the EXISTING row's key, and
    ``applies`` is the tier that row will carry: the stored tier for a mapping row
    (the tier is write-once), the submitted one for a legacy string row.
    """

    result: LessonWriteResult | None
    key: str = ""
    value: object = None
    applies: str | None = None


def lesson_rows_in_scope(rows: list[dict], repo_scope: str | None) -> list[dict]:
    """The lesson rows a write in *repo_scope* may dedup against, in stored order.

    Deduplication is scope-local: a repo-scoped lesson and a global one are different
    lessons even with close wording, so the generic dedup rules (substring, keyword
    overlap, cosine similarity) must never supersede, enrich or discard across scopes.

    A row whose value will not parse is dropped. A row whose scope is present but
    unusable belongs to no partition: it is withheld at injection, so reading it as
    unscoped would let it dedup away a real global write that then never reaches a
    prompt.
    """
    in_scope = []
    for row in rows:
        decoded = decode_lesson_value(row["value_json"])
        if decoded is UNREADABLE or _lesson_scope_unusable(decoded):
            continue
        if _lesson_scope(decoded) == repo_scope:
            in_scope.append(row)
    return in_scope


def resolve_exact_rule(
    store: VectorMemoryStore,
    lesson_rows: list[dict],
    *,
    rule: str,
    key: str,
    negative: str | None,
    category: str,
    applies: str | None,
    confidence: float,
    source: str,
) -> ExactRuleMatch | None:
    """Pass 1 of ``write_lesson``: find the stored row that IS this rule, if any.

    Resolving the exact match before the generic dedup rules makes the outcome
    independent of scan order: those rules can claim the write on an unrelated
    superset row, which must not discard an enrichment of the exact row. ``None``
    means no stored row is this rule, and the caller runs the generic rules.
    """
    from kiro_crew import vector_memory as vm  # circular import: the result types stay public there

    # lower(), not casefold(): casefold() maps ß to ss, so "Maße" and "Masse" would
    # compare equal and a clause for one would attach to the other. lower() costs a
    # missed "Straße"/"STRASSE" enrichment instead. Keep both stores on the same function.
    rule_norm = rule.strip().lower()
    effective_applies = applies
    for existing in lesson_rows:
        decoded = json.loads(existing["value_json"])
        fields = _lesson_fields(decoded)
        if fields is not None:
            # Mapping shape: the halves are separate fields, so the stored
            # ``rule`` IS the rule and identifying it needs no key confirmation,
            # whatever key the writer derived (write_lesson uses md5, the
            # onboarding import sha256). This is what lets a re-submit enrich an
            # imported lesson, which the string form could never do safely.
            #
            # Identity is the stored rule TEXT, never the key alone: a row whose
            # key and stored rule disagree would otherwise be claimed by this
            # rule and rewritten, attaching the submitted clause to a different
            # lesson and dropping the submitted rule entirely.
            stored_rule, stored_negative = fields
            if stored_rule.lower() != rule_norm:
                continue
            match_key = existing["key"]
            base = stored_rule
            stored_clause = stored_negative is not None
        elif isinstance(decoded, str):
            existing_val = decoded
            legacy_base, stored_clause = _split_stored(existing_val, rule_norm, existing["key"])
            match_key = existing["key"] if legacy_base is not None else None
            # The key still determines how to write a legacy row. Only its current
            # text can confirm that an unchanged row is safe to pin.
            if existing["key"] == key:
                legacy_base = rule.strip()
                stored_clause = existing_val != legacy_base
            if legacy_base is None:
                continue
            base = legacy_base
            stored_negative = None  # in-band; only its presence is known
        else:
            continue  # not lesson data (list, rule-less dict, ...)

        if not negative and stored_clause:
            # A bare re-submit of a rule that already carries a clause: writing the
            # bare value would delete the stored negative, so keep it.
            logger.info(
                "Keeping the stored NOT-clause on %r; re-submit carried none",
                existing["key"],
            )
            return ExactRuleMatch(
                vm.LessonWriteResult(
                    vm.LessonWriteOutcome.UNCHANGED,
                    "kept_stored_clause",
                    match_key=match_key,
                )
            )
        if fields is not None:
            # Mapping row: a re-submit that changes nothing the fields express
            # is a no-op. Category is effectively WRITE-ONCE here: it is not
            # compared or rewritten on enrichment, because the intent of a
            # re-submit-with-clause is "attach the clause", not "recategorize"
            # (correcting a category means delete + re-add). The string form
            # never stored a category for anything to have depended on.
            if negative == stored_negative:
                return ExactRuleMatch(
                    vm.LessonWriteResult(vm.LessonWriteOutcome.UNCHANGED, match_key=match_key)
                )
            stored_category = decoded.get("category")
            enriched: dict[str, object] = {
                "rule": stored_rule,
                "category": stored_category if isinstance(stored_category, str) else category,
                "negative": negative,
            }
            # Scope is write-once for the same reason, so enrichment never strips
            # one; re-scoping is a delete + re-add.
            stored_scope = _lesson_scope(decoded)
            if stored_scope:
                enriched["repo_scope"] = stored_scope
            # A trigger changes only through ``update_lesson_trigger``.
            if "trigger" in decoded:
                enriched["trigger"] = decoded["trigger"]
            # Tier is write-once too, so enrichment never demotes a standing rule
            # to a past finding. Re-tiering is its own call
            # (``update_lesson_applies``); re-scoping and recategorizing are a
            # delete + re-add.
            stored_applies = _lesson_applies(decoded)
            if stored_applies != LESSON_APPLIES_UNSTATED:
                enriched["applies"] = stored_applies
                effective_applies = stored_applies
            else:
                effective_applies = None
            target: object = enriched
        else:
            # Legacy string row. Recompose from the STORED base so a
            # case-variant re-submit attaches its clause without silently
            # re-casing the rule. A byte-identical re-submit stays a no-op (the
            # row is not churned into the new shape); an actual enrichment
            # rewrites it as a mapping, upgrading the row in place.
            target_text = base if not negative else f"{base}{_LESSON_NEGATIVE_SEP}{negative}"
            if target_text == existing_val:
                return ExactRuleMatch(
                    vm.LessonWriteResult(vm.LessonWriteOutcome.UNCHANGED, match_key=match_key)
                )
            target = {"rule": base, "category": category, "negative": negative}
        # The caller's preflight validated the value built from the SUBMITTED rule;
        # this one differs, so validate what is actually written.
        enrich_reject = store.validate_semantic(existing["key"], target, confidence, source)
        if enrich_reject is not None:
            return ExactRuleMatch(
                vm.LessonWriteResult(vm.LessonWriteOutcome.REFUSED, enrich_reject[0].value)
            )
        # Write back under the EXISTING key -- a case-variant would otherwise
        # insert a second row for the same lesson under a different md5. The
        # caller's shared tail does the write.
        return ExactRuleMatch(None, existing["key"], target, effective_applies)
    return None


def tier_permissions(existing: dict, applies: str | None) -> tuple[bool, bool]:
    """``(may_retire_existing, covering_row_arrives_less_often)`` for one scanned row.

    *existing* is the stored row the dedup scan is looking at and *applies* the
    submission's tier; the two answers gate the scan's deletions and its declines.
    """
    # A finding must never retire a standing rule. The scan's delete branches decide
    # on text alone, so a longer `on_topic` write that overlaps an `always` rule would
    # silently tombstone it. Asymmetric on purpose: an `always` write may retire an
    # `on_topic` row, since promoting guidance is what the user asks for.
    #
    # An `on_topic` write may retire only another `on_topic` row. UNSTATED rows are
    # served as standing rules at injection (and on older installs every row is
    # unstated), so they must be protected too: read and write sides classify alike.
    existing_applies = _lesson_applies(_decoded_lesson_value(existing))
    existing_is_finding = existing_applies == LESSON_APPLIES_ON_TOPIC
    submission_is_standing = applies != LESSON_APPLIES_ON_TOPIC
    may_retire_existing = submission_is_standing or existing_is_finding

    # The decline mirrors that rule. A submission is "already covered" only while the
    # covering row arrives at least as often: an `on_topic` row arrives only on its
    # topic, so declining a standing submission it contains would drop the rule from
    # every other turn, and a re-submit would be declined the same way. That one case
    # stores the submission instead, accepting a standing rule beside the finding.
    covering_row_arrives_less_often = submission_is_standing and existing_is_finding
    return may_retire_existing, covering_row_arrives_less_often


def lesson_keywords(text: str) -> set[str]:
    """Extract significant words from a lesson rule, ignoring stop words.

    A word is a run of letters, digits, underscores and combining marks, so a word whose
    vowel signs or virama are combining marks (Devanagari, Tamil) is one keyword, and the
    "longer than 2" rule counts its code points, marks included. Text with no combining
    mark splits exactly as ``\\W+`` splits it (``memory_lesson_words.keywords``, which the
    dedup checks also read, through a folded copy).
    """
    return _lesson_word_rules.keywords(text)


def _lesson_words(text: str) -> set[str]:
    """The ``\\w+`` words of *text*, plus the ``cjk_parts`` of those holding CJK text.

    An unspaced CJK sentence is one ``\\w+`` word that no other text shares.
    """
    return set(re.findall(r"\w+", text)) | cjk_parts(text)


#: Entries in the row ``cjk_parts`` memo: one per lesson text, at the width of the
#: row token memo it is paired with (``_cjk_parts_reader``).
_ROW_CJK_PARTS_CACHE_SIZE = 4_096


@functools.lru_cache(maxsize=_ROW_CJK_PARTS_CACHE_SIZE)
def _row_cjk_parts(text: str) -> frozenset[str]:
    """Memoised ``cjk_parts`` of one lowercased lesson text.

    A lesson that carries a negative clause holds the non-ASCII separator, so the
    ASCII shortcut in ``cjk_parts`` never fires for it and every ranking would
    otherwise rescan each such row word by word. Keyed on the text itself, like
    the row token memo, so a row whose value changes hashes to a different entry.
    """
    return frozenset(cjk_parts(text))


def _cjk_parts_reader(
    row_tokens: Callable[[str], frozenset[str]],
) -> Callable[[str], set[str] | frozenset[str]]:
    """The ``cjk_parts`` reader that pairs with *row_tokens*: memoised only when it is.

    ``_row_stem_tokens_for_scan`` returns the memo only for a pass that fits the
    cache; a wider pass cannot hit either memo, so both stay uncached together.
    """
    return _row_cjk_parts if row_tokens is _text_scoring._row_stem_tokens else cjk_parts


def _lesson_row_tokens(tokens: frozenset[str], parts: set[str] | frozenset[str]) -> frozenset[str]:
    """A lesson's memoised row *tokens*, plus its stemmed ``cjk_parts`` *parts*."""
    return tokens | _text_scoring._stem_words(set(parts)) if parts else tokens


def find_contradiction_candidates(
    store: VectorMemoryStore,
    rule: str,
    threshold_low: float = 0.4,
    threshold_high: float = 0.85,
    rule_emb: list[float] | None = None,
    repo_scope: str | None = None,
) -> list[dict]:
    """Find lessons related to rule but not caught by standard dedup.

    Returns lessons with cosine similarity in [threshold_low, threshold_high)
    — candidates that may contradict the new rule. Pass ``rule_emb`` to reuse
    an embedding already computed by the caller and avoid a second blocking
    embed of the identical text.

    Candidates are scope-local (stored ``repo_scope`` equals *repo_scope*):
    superseding deletes the losing row, and one repository's exception must not
    retire a global rule for every other repository.

    Each row carries its ``applies`` tier, because the caller refuses to let a past
    finding retire a standing or untiered rule and can only do so for a row whose
    tier it can read.
    """
    if rule_emb is None:
        rule_emb = store._try_embed(rule) if store.embed_fn else None
    if not rule_emb:
        return []
    # Builds the query-side work (vector + its norm) once for the whole scan,
    # same reasoning as _rank_lessons / get_semantic_context. A row with no
    # stored embedding, or one at a different dimensionality, scores 0.0 —
    # which threshold_low's default of 0.4 already excludes without an
    # explicit skip.
    similarity = store._stored_similarity_scorer(rule_emb)
    candidates = []
    for existing in store.get_lessons():
        sim = similarity(existing)
        if not threshold_low <= sim < threshold_high:
            continue
        decoded = decode_lesson_value(existing["value_json"])
        if decoded is UNREADABLE or _lesson_scope_unusable(decoded):
            continue
        if _lesson_scope(decoded) != repo_scope:
            continue
        # Rendered text, not str(): a mapping-shaped row would otherwise
        # hand its Python repr to the contradiction prompt as the "rule".
        existing_val = _lesson_display_text(decoded)
        if not existing_val:
            continue
        # The stored body travels with the candidate. The sweep's delete runs
        # minutes later, after an LLM verdict, and ``_lesson_key`` keys on rule
        # text plus scope alone, so a re-tier in between (delete + re-add) puts
        # a different row under the same key. Passing this body back as
        # ``expect_value_json`` makes the delete compare-and-delete, so it
        # cannot tombstone the replacement.
        candidates.append(
            {
                "key": existing["key"],
                "rule": existing_val,
                "similarity": sim,
                "applies": _lesson_applies(decoded),
                "value_json": existing["value_json"],
                # The row's writer, so the sweep can refuse to let a model verdict
                # retire a lesson a person saved on purpose.
                "source": existing.get("source"),
            }
        )
    candidates.sort(key=lambda x: x["similarity"], reverse=True)
    return candidates[:5]


def has_any_lesson(store: VectorMemoryStore) -> bool:
    """Whether any active row decodes to RENDERABLE lesson data, ignoring scope.

    Distinguishes "this store is not populated yet" from "this store is
    populated but nothing is in scope for this project". Those look identical
    in a rendered context block and need opposite handling: the first means the
    JSONL store is still the authority, the second means this store already
    answered and the JSONL store must stay silent.

    A ``lesson.*`` key is not enough: an import or legacy migration can leave a row
    every renderer skips, and counting it would silence the JSONL store while nothing
    renders. The shared predicate keeps this check aligned with rendering.

    Selects only ``key`` and ``value_json``, never the embedding blobs. The key proves
    whether a legacy in-band separator marks a clause. Read through the key index,
    as recall's lesson rows are (:func:`_lesson_rows_sql`). One lesson that renders
    answers it, so the first few are read before the whole population.
    """
    sql = _lesson_rows_sql(store, "key, value_json")
    for limit in (_FIRST_LESSONS, -1):
        rows = store._fetch_all_locked(f"{sql} LIMIT {limit}", read=_LESSON_TEXTS)
        for row in rows:
            decoded = decode_lesson_value(row["value_json"])
            if decoded is not UNREADABLE and _renderable_lesson_text(decoded, row["key"]):
                return True
        if len(rows) < _FIRST_LESSONS:
            break
    return False


#: The lessons :func:`has_any_lesson` reads first. Almost every stored lesson renders.
_FIRST_LESSONS = 8

#: The ``semantic_memory`` view's columns, read from the relation under it.
_LESSON_COLUMNS = (
    "key, value_json, confidence, source, created_at, updated_at, is_deleted, embedding"
)

_LESSON_ROWS = _one_step_reads.PackedRows(
    *_LESSON_COLUMNS.split(", "), real="confidence", vector="embedding"
)
_LESSON_TEXTS = _one_step_reads.text_rows("key", "value_json")


def _lesson_rows_sql(store: VectorMemoryStore, columns: str) -> str:
    """A read of the live ``lesson.*`` rows a recall makes, through the key index.

    ``key LIKE 'lesson.%'`` alone is read through the kind or ``is_deleted`` index,
    which visits every fact. The same rows start with ``l`` or ``L`` (``LIKE`` folds
    ASCII case), so the two key ranges let SQLite read only those keys and the
    ``LIKE`` keeps the match exactly as it was. ``+`` keeps ``is_deleted`` and the
    crew lineage's kind guard (empty on v1) off an index, or SQLite would still pick it.

    A row holding a BLOB in a column these reads use is left out
    (:data:`_NO_BLOB_SQL`); a BLOB key or ``is_deleted`` fails the key range or the
    ``= 0`` already.
    """
    return (
        f"SELECT {columns} FROM {store._sem_rel} "
        f"WHERE +is_deleted = 0{store._sem_guard.replace(' kind ', ' +kind ')} "
        "AND (key >= 'L' AND key < 'M' OR key >= 'l' AND key < 'm') AND key LIKE 'lesson.%'"
        f"{_NO_BLOB_SQL}"
    )


#: Leaves out a lesson row edited by hand to hold a BLOB where text belongs: the
#: journal leaves it out (``memory_record_metadata.binary_columns``), so the lesson
#: reads, the lists, the counts and the deletes built on them do too. In SQL, so a
#: paged read still returns whole pages.
_NO_BLOB_SQL = "".join(
    f" AND typeof({column}) != 'blob'"
    for column in ("value_json", "confidence", "source", "created_at", "updated_at")
)


def get_lessons(
    store: VectorMemoryStore,
    limit: int | None = None,
    offset: int = 0,
    *,
    after_key: str | None = None,
) -> list[dict]:
    """Return lesson.* entries ordered by most recently updated.

    ``offset`` skips that many of the NEWEST rows and is honoured only with
    a positive ``limit``: it exists so a paging reader (``GET /api/lessons``)
    can walk back through the population one bounded window at a time
    without materializing the rows it skips. The unbounded read has nothing
    to page and ignores it.

    Rows sharing one ``updated_at`` (routine on a coarse Windows clock) are ordered
    by ``key``, so :func:`rank_lessons` ties and a paged ``LIMIT/OFFSET`` walk run
    over a total order and never skip or repeat a row while no lesson is written.
    ``key`` is unique in both lineages (``rowid`` is not readable through the crew
    view); its md5 order gives the same order on every read, not recency.

    ``after_key`` reads in ``key`` order instead, only the rows whose key sorts after
    it (``""`` reads from the first): a keyset page for a reader that resumes between
    pages (a memory move), since an edit moves a lesson's ``updated_at``, never its key.
    """
    if after_key is not None:
        sql = _lesson_rows_sql(store, _LESSON_COLUMNS) + " AND key > ? ORDER BY key LIMIT ?"
        rows = store._fetch_all_locked(
            sql, (after_key, -1 if limit is None else limit), read=_LESSON_ROWS
        )
        return [dict(r) for r in rows]
    sql = _lesson_rows_sql(store, _LESSON_COLUMNS)
    # On the same concurrent context-injection path as get_semantic_context
    # (get_lessons_context runs on executor threads while lesson writes are
    # offloaded to workers), so the fetch must be serialized on the shared
    # connection. _db_lock is reentrant, so callers that already hold it
    # remain safe.
    if limit is not None and limit > 0:
        sql += " ORDER BY updated_at DESC, key LIMIT ? OFFSET ?"
        rows = store._fetch_all_locked(sql, (limit, max(0, offset)), read=_LESSON_ROWS)
        return [dict(r) for r in rows]
    # Unbounded: the whole population the similarity scorers rank over, so it
    # is counted as a population scan; the LIMIT branch is not.
    rows = store._fetch_all_locked(sql, scan="semantic", read=_LESSON_ROWS)
    return newest_first([dict(r) for r in rows])


def newest_first(rows: list[dict]) -> list[dict]:
    """Order lesson *rows* in place by ``updated_at DESC, key``, and return them.

    For rows read whole: SQLite's sorter would copy every vector twice. Both orders are
    one, because SQLite compares the bytes of UTF-8 and Python the code points, and
    UTF-8 keeps the order of the code points. ``reverse`` keeps equal stamps in key order.
    """
    rows.sort(key=lambda row: row["key"])
    rows.sort(key=lambda row: row["updated_at"], reverse=True)
    return rows


def count_lessons(store: VectorMemoryStore) -> int:
    """Return the number of live lessons without materializing them.

    ``get_lessons()`` returns full row dicts (including embedding blobs);
    callers that only need the COUNT (the status paths poll it every few
    seconds per client) must not pull every lesson row into memory just to
    ``len()`` it. Same predicate and ``_db_lock`` serialization as
    ``get_lessons``, so it is safe from executor threads and the loop
    alike and always agrees with ``len(get_lessons())``. The status paths poll it, so the
    answer is kept until a write moves the store's change token (:mod:`count_cache`).
    """

    def count() -> int:
        rows = store._fetch_all_locked(
            "SELECT COUNT(*) AS n FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
            + _NO_BLOB_SQL
        )
        return int(rows[0]["n"]) if rows else 0

    return _count_cache.cached_count(store, "lessons", count)


def count_session_lessons(store: VectorMemoryStore, project_dir: str | Path | None) -> int:
    """The lessons a session on *project_dir* may be shown.

    The same rows :func:`get_lessons_context` counts as its ``Showing N of M
    lessons`` total: eligible now, decoding to non-empty text, and in scope for
    *project_dir*. :func:`count_lessons` counts every stored row instead, so a
    reply carrying both would give two totals for one word. Eligibility is judged
    at recall time (validity windows, a recall's ``as_of``), so this is not kept
    in the count cache. Reads only ``key`` and ``value_json``, not the embedding
    blobs ``get_lessons()`` carries, and nothing when this recall already rendered
    its lesson block for *project_dir*: that block's total is the answer.
    """
    answers = recall_filters.shared_eligibility(store)
    if answers is not None and (key := _block_total_key(project_dir)) in answers:
        return answers[key]
    with store._db_lock:
        rows = store._fetch_all_locked(
            _lesson_rows_sql(store, "key, value_json"), read=_LESSON_TEXTS
        )
        lesson_rows = store._eligible_rows(rows, "directive")
    return len(_renderable_entries(lesson_rows, project_dir))


def _block_total_key(project_dir: str | Path | None) -> tuple[str, str | Path | None]:
    """Where one recall's share keeps the total its lesson block counted."""
    return ("lesson_block_total", project_dir)


def has_any_decodable_lesson(store: VectorMemoryStore) -> bool:
    """Whether any active ``lesson.*`` row holds JSON that decodes at all.

    The tier-authority test for the lessons list (``GET /api/lessons``), looser than
    ``has_any_lesson()`` on purpose: the list shows every row that decodes, marked
    withheld when needed, so it stays deletable. Only undecodable rows are dropped,
    so a store holding only those leaves the JSONL tier as the authority. Reads
    every active lesson row's ``value_json`` and decodes until one succeeds. The
    status paths poll it beside ``count_lessons``, so the answer is kept until a
    write moves the store's change token (:mod:`count_cache`).
    """

    def check() -> bool:
        rows = store._fetch_all_locked(
            "SELECT value_json FROM semantic_memory WHERE is_deleted = 0 AND key LIKE 'lesson.%'"
        )
        return any(decode_lesson_value(row["value_json"]) is not UNREADABLE for row in rows)

    return _count_cache.cached_count(store, "decodable_lessons", check)


def delete_lesson(
    store: VectorMemoryStore,
    rule_substring: str,
    repo_scope: str | None = None,
    *,
    exact: bool = False,
    keep_one: bool = False,
) -> bool:
    """Delete lessons whose value contains rule_substring.

    *keep_one* deletes only the EXTRA copies: matched rows are grouped by their
    whole stored row (see ``_keep_one_identity``),
    the oldest row of each group (``created_at``, then ``key``) stays, and the
    rest go. Two different lessons never share a group, so a broad substring
    cannot remove the last copy of any lesson in this mode.

    Substring matching on the rule text is deliberate: a user targets a
    lesson by a fragment of its rule rather than retyping the whole thing.
    *exact* narrows the text match to the whole rendered lesson text
    (case-insensitive, surrounding whitespace ignored): a caller that holds
    the full text -- a table row's Delete button -- names ONE row, where the
    substring path would also take every longer rule containing it. The
    scope selector applies identically in both modes.
    A lesson's identity is the pair ``(rule, repo_scope)`` -- the scope is
    folded into the semantic key so a scoped and a global lesson sharing
    rule text are two distinct rows, and the selector decides which of
    them a delete reaches. When *repo_scope* is None (the default) scope
    stays out of the match and every substring hit is deleted. When it is
    given, a row is deleted only when it ALSO carries that scope --
    compared canonically on both sides, so the two never disagree over
    trailing-slash / backslash forms and the canonical form of an empty
    selector targets the unscoped (global) rows specifically. A nonempty
    selector the write surface would refuse -- a bare ``/``, an absolute
    path, a dot segment -- is refused with :class:`ValueError` rather than
    canonically folded onto rows the caller never named. A STORED scope
    that is present but unusable marks a scoped-but-broken row, which the
    injection gate withholds; a scope-selective delete never claims such a
    row, and the unselective (absent) path is what removes it.

    A blank (empty or whitespace-only) *rule_substring* is refused with
    :class:`ValueError` on the plain substring path: every rule contains the
    empty string, so it would delete every lesson. *exact* (names only a
    blank row) and *keep_one* (never removes a lesson's last copy) stay open.
    """
    if not exact and not keep_one and not rule_substring.strip():
        raise ValueError("rule substring is blank: it would match every lesson")
    if repo_scope is not None and scope_selector_is_inadmissible(repo_scope):
        raise ValueError(f"repo_scope does not name a usable scope: {repo_scope!r}")
    deleted = False
    scope_selective = repo_scope is not None
    wanted_scope = canonical_scope(repo_scope) if scope_selective else None
    wanted_text = rule_substring.lower().strip()
    matched: list[tuple[dict[str, Any], str]] = []
    for e in store.get_lessons():
        val = decode_lesson_value(e["value_json"])
        if val is UNREADABLE:
            # A damaged row's scope cannot be read, and keep_one must never keep it
            # over a valid copy of its text, so only a delete with neither reaches
            # it, matched on its raw stored text.
            if scope_selective or keep_one:
                continue
            val = e["value_json"]
        # Match against the rendered lesson text so a mapping-shaped row is
        # matched on its rule/clause, not on its repr (which would let a
        # substring like "category" delete every imported lesson). Rows with
        # no lesson shape fall back to str() so junk rows stay deletable.
        text = _lesson_display_text(val) or str(val)
        if exact:
            if text.lower().strip() != wanted_text:
                continue
        elif rule_substring.lower() not in text.lower():
            continue
        # ``_lesson_scope`` reads a mapping row's scope and normalises a legacy
        # string row (which cannot carry one) to None -- the same reader the
        # injection gate uses, so delete and inject agree on what a row's scope
        # is. Canonicalise it before comparing so the two sides fold identically.
        #
        # A row whose stored scope is PRESENT but unusable (an imported "/",
        # a non-string) is scoped-but-broken, not global: the injection gate
        # withholds it via the same classifier, so a scope-selective delete
        # never claims it -- an all-slash stored scope would otherwise fold
        # to None and be tombstoned by the explicit-global selector. Such a
        # row stays reachable through the unselective (absent) path, which
        # is how junk rows stay deletable.
        if scope_selective:
            if _lesson_scope_unusable(val):
                continue
            if canonical_scope(_lesson_scope(val)) != wanted_scope:
                continue
        if not keep_one:
            store.delete_semantic(e["key"], "user_explicit")
            deleted = True
            continue
        matched.append((e, _keep_one_identity(val)))
    if not keep_one:
        return deleted
    # Only rows the prompt can serve take part. A row outside its validity
    # window, superseded or otherwise withheld is never the survivor (the
    # lesson would vanish from prompts with an active copy deleted) and is
    # never removed here either.
    servable = {r["key"] for r in store._eligible_rows([m[0] for m in matched], "directive")}
    matched = [m for m in matched if m[0]["key"] in servable]
    # A row's record metadata (validity window, subject, scope facets) is
    # part of the lesson as well: two rows that differ in any of it are not
    # copies, so a copy valid for longer is never traded for one that expires.
    facets = {
        r["key"]: json.dumps(r.get("record_metadata") or {}, sort_keys=True)
        for r in store.with_record_metadata([m[0] for m in matched])
    }
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e, identity in matched:
        groups.setdefault((identity, facets[e["key"]]), []).append(e)
    for rows in groups.values():
        rows.sort(key=lambda r: (str(r.get("created_at") or ""), str(r["key"])))
        if len(rows) < 2:
            continue
        # The rows are a snapshot. A survivor whose body differs from the
        # snapshot (a clause attached, a re-tier) may not be a copy of the
        # others, so the group is left alone; each extra is a
        # COMPARE-AND-DELETE on the body read here, so a copy enriched
        # since is kept, not tombstoned.
        survivor = store.get_semantic(rows[0]["key"])
        if survivor is None or survivor.get("value_json") != rows[0]["value_json"]:
            continue
        for extra in rows[1:]:
            if store.delete_semantic(
                extra["key"], "user_explicit", expect_value_json=extra["value_json"]
            ):
                deleted = True
    return deleted


def _keep_one_identity(val: object) -> str:
    """What makes two stored lesson rows copies of one lesson for ``keep_one``.

    The WHOLE stored value, not a chosen subset of its fields: any stored
    difference (a NOT-clause, a tier, a scope, a field added later) makes two
    rows different lessons, so ``keep_one`` never removes one. Only the rule
    and clause text compare case-insensitively with edge whitespace ignored,
    and an admissible scope compares canonically, matching how a plain delete
    and the write path read them. A rule that itself contains the clause
    separator stays apart from a rule plus a clause, since their stored values
    differ.
    """
    if not isinstance(val, dict):
        return json.dumps(["text", str(val).lower().strip()])
    # An absent field and a null one read the same on every path.
    norm = {k: v for k, v in val.items() if v is not None}
    for field in ("rule", "negative"):
        if isinstance(norm.get(field), str):
            norm[field] = norm[field].lower().strip()
    if "repo_scope" in norm and not _lesson_scope_unusable(val):
        norm["repo_scope"] = canonical_scope(_lesson_scope(val))
    return json.dumps(["value", norm], sort_keys=True, default=repr)


def _with_topic_index(
    store: VectorMemoryStore,
    block: str,
    directives: list[tuple[dict, str]],
    kept: list[tuple[object, str]],
    mode: str,
    hard_cap: int,
) -> str:
    """*block* with the topic index of the rules it left out, under ``enforce``.

    Under ``shadow`` the block is returned unchanged and the index ``enforce``
    would add is recorded on the receipt. The index fits the room *hard_cap*
    leaves after the block (0: no ceiling), so the ceiling that bounds the lesson
    blocks still holds. A failure leaves the block unchanged.
    """
    # One for the newline the index adds before itself.
    room = hard_cap - len(block) - 1 if hard_cap else _topic_index.INDEX_CHARS_CAP
    if room <= 0:
        return block
    kept_ids = {id(row) for row, _ in kept}
    omitted = [entry for entry in directives if id(entry[0]) not in kept_ids]
    try:
        # shortcut: a vector of the store's width from an older embedding space
        # still groups (labels come from the text, so the index stays readable);
        # check the recorded space if a provider switch leaves many such rows.
        topics = _topic_index.group(omitted, directives, dim=int(store._embedding_dim))
        index, shown = _topic_index.render(topics, len(omitted), room)
    except Exception:  # noqa: BLE001 -- an index is optional; the rule block is not
        logger.warning("Could not build the lesson topic index", exc_info=True)
        return block
    if not index:
        return block
    if mode == _topic_index.MODE_SHADOW:
        injection_receipts.record_stage(
            injection_receipts.LESSON_TOPIC_INDEX,
            mode=mode,
            policy=_topic_index.POLICY_VERSION,
            chars=len(index) + 1,
            topics=_topic_index.receipt_topics(shown),
        )
        return block
    # The omission notice ends the block with a blank line; the index sits after
    # the notice and keeps that blank line after itself.
    return block.rstrip("\n") + "\n" + index + "\n\n"


def get_lessons_context(
    store: VectorMemoryStore,
    query_text: str = "",
    cap: int = 0,
    project_dir: str | Path | None = None,
    *,
    recall_query: _RecallQuery | None = None,
    background: bool = False,
    hard_cap: int = 0,
    directive_budget: int = 0,
    experience_budget: int = 0,
    authority_order: str = "off",
    lesson_fold: str = "off",
    relevance_rule: str = "off",
    lesson_topic_index: str = "off",
    exclude_keys: frozenset[str] = frozenset(),
) -> str:
    """Format lessons for prompt injection, most relevant first.

    Lessons are ranked against *query_text* by rarity-weighted word overlap:
    on the same 0.6/0.4 hybrid scale as :meth:`get_semantic_context` when the
    query has a vector, and on that overlap alone when it has none (see
    ``rank_lessons``), then emitted until *cap* characters are used. Ranking is
    relevance-only — neither ``source`` nor ``confidence`` contributes — so an
    unrelated user-taught rule cannot displace a relevant inferred one, unless
    *authority_order* is ``enforce`` or ``newest_first``.

    Args:
        query_text: Request to rank against. Empty keeps recency order for
            explicit recall, never as filler in background admission.
        background: Preserve all eligible in-scope rules. Ranking is hybrid when
            *recall_query* carries a vector (``startup_lesson_query``) and
            lexical otherwise; a space change since that vector was embedded
            ranks lexically instead of raising. Below the ``hard_cap`` ceiling the
            block is returned complete; only when the full set exceeds that
            ceiling does admission fall back to the ordinary lessons budget
            ``cap``. Extraction source does not establish optionality.
        cap: Character budget. In explicit recall it is the sole limit. In
            background admission it is not consulted below the ceiling; above
            the ceiling it becomes the ordinary target (bounded by
            ``hard_cap``). 0 means no ordinary budget, so an overflowing
            background block falls back to the ``hard_cap`` ceiling alone.
        hard_cap: Model-safety ceiling for background admission. It is both
            the admission gate -- content at or below it is returned
            byte-identical, dropping no rule -- and the upper bound the
            effective overflow budget is never allowed to exceed. 0 means no
            ceiling (unbounded).
        project_dir: The session's active project, used only by the
            ``repo_scope`` gate. Omitting it withholds every scoped lesson.
        authority_order: ``memory.rule_authority_order`` for a background
            read (:mod:`kiro_crew.memory_rule_authority`). ``off`` keeps the
            rule block's order; ``enforce`` orders the rule block by authority level, keeping the
            authored-before-untagged split and request relevance inside a level;
            ``newest_first`` does the same and then puts the newest user-taught
            rules at the head (``memory_rule_authority.newest_taught_first``).
        lesson_fold: ``memory.lesson_fold`` for a background read
            (:mod:`kiro_crew.memory_lesson_fold`). ``off`` keeps the rule block;
            ``enforce`` leaves folded rows out of the rule block and says how
            many.
        relevance_rule: ``memory.relevance_rule`` for a background read
            (:mod:`kiro_crew.memory_relevance_rule`). ``off`` admits the
            findings tier on any shared stemmed word; ``enforce`` admits the
            tier only on a shared token of that rule. The rule block is the same under every mode.
        lesson_topic_index: ``memory.lesson_topic_index`` for a background read
            (:mod:`kiro_crew.memory_lesson_topic_index`). ``off`` adds nothing;
            ``shadow`` records the index on the receipt and adds nothing;
            ``enforce`` adds the index of the rules the budget left out after the
            rule block. What the rule block keeps is the same under every mode.
        exclude_keys: lesson keys already sent whole in the same prompt (the
            session's pinned memory). They are left out before ranking, so their
            budget goes to the next lessons and they are not counted as omitted.
    """
    # Scope is applied BEFORE the counts are taken, so a lesson withheld as
    # out-of-scope is not reported as "omitted" -- omitted means "did not fit
    # the budget", and conflating the two would tell the model that rules it
    # should never see are being kept from it for space.
    with store._db_lock:
        try:
            store._check_recall_query(recall_query)
        except _RecallSpaceChanged:
            if not background:
                raise
            # The embedding space moved between the startup embed and this read.
            # Rank keyword-only rather than compare vectors from two spaces; the
            # check and the read share this lock, so no row read below is scored
            # against the stale vector. Explicit recall retries in ``recall``.
            recall_query = _RecallQuery(None, None, None)
        lesson_rows = store._eligible_rows(store.get_lessons(), "directive")
        if exclude_keys:
            lesson_rows = [row for row in lesson_rows if row.get("key") not in exclude_keys]
        fold_mode = lesson_fold_mode_from(lesson_fold) if background else _lesson_fold.MODE_OFF
        # Read with the rows, under the same lock, so the vectors and the space
        # they are compared in come from one snapshot.
        fold_space = _lesson_fold.store_space(store) if fold_mode != _lesson_fold.MODE_OFF else None
    entries = _renderable_entries(lesson_rows, project_dir)
    answers = recall_filters.shared_eligibility(store)
    if answers is not None and not exclude_keys:
        answers[_block_total_key(project_dir)] = len(entries)
    if not entries:
        return ""
    if background:
        # Two tiers, two budgets, and the split is AUTHORED rather than
        # inferred (see ``_lesson_applies``). Standing rules -- plus every row
        # whose author named no tier -- go in the directive block, which is
        # the one the prompt tells the agent to always follow. Rows the
        # author marked as past findings go in a separate, much smaller
        # experience block, because carrying every past finding into an
        # unrelated conversation is what made a bare "hi" expensive.
        #
        # Both budgets are supplied by the caller and are window-INDEPENDENT.
        # Deriving one shared allowance from the model window instead makes
        # startup injection scale with the window, so moving from a 200K to a
        # 1M model multiplies it about fivefold for a user who changed nothing.
        #
        # Ranking puts rules relevant to this request first. A caller that
        # hands in a startup query vector (``startup_lesson_query``) gets the
        # hybrid score; with none, ranking is lexical and embeds nothing here.
        ranked = (
            store._rank_lessons(
                entries,
                query_text,
                recall_query=recall_query or _RecallQuery(None, None, None),
            )
            if query_text
            else entries
        )
        # Within the rule tier, AUTHORED directives are ordered ahead of
        # unclassified rows. Unclassified is this reader's safe-direction guess
        # about a row whose author never said what it was; an authored directive
        # is the user stating outright that it must always apply. Ranked
        # together, a pile of untagged rows displaces exactly the rules the user
        # was most explicit about.
        authored: list[tuple[dict, str]] = []
        untagged: list[tuple[dict, str]] = []
        experiences: list[tuple[dict, str]] = []
        # Same width guard as the render memo: a pass wider than the memo cannot hit it.
        tier_of = (
            _stored_lesson_applies
            if len(ranked) <= _LESSON_RENDER_CACHE_SIZE
            else _stored_lesson_applies.__wrapped__
        )
        for entry in ranked:
            applies = tier_of(entry[0]["value_json"])
            if applies == LESSON_APPLIES_ON_TOPIC:
                experiences.append(entry)
            elif applies == LESSON_APPLIES_UNSTATED:
                untagged.append(entry)
            else:
                authored.append(entry)
        order_mode = rule_authority_order_mode_from(authority_order)
        # Every mode but ``off`` puts the authority level ahead of the authored-first
        # split, which still holds inside a level, as does request relevance. Same
        # rows, so the room below is the same under every mode.
        directives = authored + untagged
        if order_mode != _rule_authority.MODE_OFF:
            directives = _rule_authority.by_authority(directives)
        fold_header = ""
        if fold_space is not None:
            # The kept copy is chosen by authority, then recency, not by request
            # relevance, so under a tight budget it can rank below the copy it
            # replaced; both say the same rule.
            space, dim = fold_space
            pairs = _lesson_fold.fold_pairs(directives, entries, space=space, dim=dim)
            folded = {key for _, key in pairs}
            if folded:
                directives = [e for e in directives if e[0].get("key") not in folded]
                fold_header = "\n" + _lesson_fold.FOLD_NOTICE.format(count=len(folded))
            injection_receipts.record_stage(
                injection_receipts.LESSON_FOLD,
                mode=fold_mode,
                policy=_lesson_fold.POLICY_VERSION,
                would_drop=sorted(folded),
                pairs=pairs,
            )
        if order_mode == _rule_authority.MODE_NEWEST_FIRST:
            # The fold keeps every user-taught rule, so each rule that leads is in *directives*.
            directives = _rule_authority.newest_taught_first(directives, entries)
        unclassified = len(untagged)
        # Scrubbed for the block only: ranking, the fold and the topic index read
        # the stored text.
        placed_directives = startup_lesson_entries(directives)
        # The model-safety ceiling bounds the two blocks TOGETHER, and the
        # directive block is served first: when room is short, a past finding
        # yields to a standing rule rather than the two sharing the shortfall.
        directive_tier: dict[str, Any] = {
            "header": LESSON_RULES_HEADER + "]" + fold_header,
            "footer": "[End of learned corrections]",
            "omission": (
                "[Context budget: omitted {count} of {total} retained rules above the "
                "{limit}-character rule budget. This is a BUDGET limit, not a judgement "
                "that they stopped applying: read them with learn_list or use "
                "memory_recall.]"
            ),
        }
        if directive_budget:
            directive_room = tighter_lesson_budget(directive_budget, hard_cap)
        else:
            # A caller that names NO tier budget keeps the shipped two-stage
            # contract: the rule block is COMPLETE below the model-safe ceiling
            # whatever ``cap`` says -- the pinned retain-every-eligible-in-scope-
            # rule invariant -- and only an overflow, where that invariant is
            # already unmet, falls back to the ordinary lessons budget. Naming a
            # tier budget is what asks for a window-independent bound instead,
            # so the two mechanisms never both decide one block.
            whole = render_lesson_tier(placed_directives, 0, **directive_tier)[0]
            directive_room = (
                0
                if not hard_cap or len(whole) <= hard_cap
                else tighter_lesson_budget(cap, hard_cap)
            )
        if order_mode != _rule_authority.MODE_OFF:
            injection_receipts.record_stage(
                injection_receipts.RULE_AUTHORITY_ORDER,
                mode=order_mode,
                policy=_rule_authority.POLICY_VERSION,
            )
        kept_directives: list[tuple[object, str]] = []
        directive_block, directive_omitted = render_lesson_tier(
            placed_directives,
            directive_room,
            omission_kind=context_omissions.LESSON_RULES,
            kept_out=kept_directives,
            **directive_tier,
        )
        topic_mode = lesson_topic_index_mode_from(lesson_topic_index)
        if directive_omitted and topic_mode != _topic_index.MODE_OFF:
            directive_block = _with_topic_index(
                store, directive_block, directives, kept_directives, topic_mode, hard_cap
            )
        # ``max(1, …)`` rather than the bare remainder: ``tighter_lesson_budget``
        # reads 0 as "no limit from this source", so a directive block that
        # consumed the whole ceiling would hand the experience tier an
        # UNBOUNDED budget -- the exact inversion of what no room left means.
        # A budget of 1 fits no lesson and renders the labelled
        # everything-omitted block, which overshoots the ceiling by the notice
        # and is the documented trade: a silent empty block is indistinguishable
        # from "this user has no findings".
        experience_room = tighter_lesson_budget(
            experience_budget,
            max(1, hard_cap - len(directive_block)) if hard_cap else 0,
        )
        relevance_mode = relevance_rule_mode_from(relevance_rule)
        asked = bool(experiences and query_text.strip())
        withheld = asked and not store._any_lesson_overlap(experiences, query_text)
        # The shared rule matches a subset of the stemmed-word test, so it can
        # only withhold a tier that test admitted, never admit one it withheld.
        withheld_by_rule = (
            asked
            and not withheld
            and relevance_mode != _relevance_rule.MODE_OFF
            and not store._any_lesson_overlap(experiences, query_text, significant=True)
        )
        kept_experiences: list[tuple[object, str]] = []
        if withheld or withheld_by_rule:
            # Nothing here is about this request, so spend none of the allowance
            # on it. A finding is DEFINED as material worth having when the task
            # touches it; newest-first filler is not a weaker version of that, it
            # is unrelated by construction -- and it never rescued a near-miss
            # either, since it surfaces the NEWEST rows rather than the closest
            # ones. A bare greeting lands here too: it names no topic, so no
            # finding is on it. The frame still renders, which is what turns "you
            # have findings, none matched, go ask" into something the next turn
            # can act on rather than an absence it cannot see.
            experience_block = render_withheld_tier(
                len(experiences),
                omission_kind=context_omissions.LESSON_FINDINGS,
                header="[Learned experience — past findings]",
                footer="[End of learned experience]",
                notice=(
                    "[Withheld all {total} past findings: none of them share "
                    "wording with this request. They are NOT gone and this is not "
                    "a budget limit -- call memory_recall with a specific "
                    "question, or learn_list, when the task turns out to touch "
                    "one.]"
                ),
            )
            experience_omitted = len(experiences)
        else:
            experience_block, experience_omitted = render_lesson_tier(
                startup_lesson_entries(experiences),
                experience_room,
                omission_kind=context_omissions.LESSON_FINDINGS,
                kept_out=kept_experiences,
                header=(
                    "[Learned experience — past findings, relevant ones first.\n"
                    "Reference material, not standing rules; call memory_recall for more.]"
                ),
                footer="[End of learned experience]",
                omission=(
                    "[Context budget: omitted {count} of {total} past findings above the "
                    "{limit}-character findings budget. This is a BUDGET limit, not a "
                    "judgement that they stopped applying: call memory_recall or "
                    "learn_list for the rest.]"
                ),
            )
        # Observability without new state: the two blocks are separately
        # labelled in the prompt and each omission notice names its own
        # counts, so what was injected is readable from the prompt itself.
        # A counter stashed on the store would race between two sessions
        # rendering against one instance and could report either one's
        # numbers to the other.
        logger.debug(
            "background lessons: directives=%d/%d chars=%d unclassified=%d "
            "experiences=%d/%d chars=%d",
            len(directives) - directive_omitted,
            len(directives),
            len(directive_block),
            unclassified,
            len(experiences) - experience_omitted,
            len(experiences),
            len(experience_block),
        )
        memory_usage.note_lessons(store, [*kept_directives, *kept_experiences])
        return directive_block + experience_block
    total = len(entries)
    ranked = (
        store._rank_lessons(entries, query_text, recall_query=recall_query)
        if query_text
        else entries
    )
    order = "most relevant" if query_text else "most recent"

    def render(rows: list[tuple[dict, str]]) -> str:
        header = LESSON_RULES_HEADER
        if len(rows) < total:
            header += (
                f"\nShowing {len(rows)} of {total} lessons, {order} first; "
                f"{total - len(rows)} omitted."
            )
        body = "\n".join(f"- {text}" for _, text in rows)
        return f"{header}]\n{body}\n{_EXPLICIT_LESSONS_FOOTER}"

    if not cap:
        injection_receipts.note_recalled_lessons(ranked)
        memory_usage.note_lessons(store, ranked)
        return render(ranked)
    whole = render(ranked)
    if len(whole) <= cap:
        injection_receipts.note_recalled_lessons(ranked)
        memory_usage.note_lessons(store, ranked)
        return whole

    # Each entry is judged against the RENDERED block, frame included, so an
    # admitted entry never has to be trimmed back out. Skip rather than stop,
    # and apply the skip to the first entry too: one long lesson anywhere in
    # the ranking, top included, must not discard every shorter one behind it
    # that still fits.
    selected: list[tuple[dict, str]] = []
    for entry in ranked:
        if len(render([*selected, entry])) <= cap:
            selected.append(entry)
    if not selected:
        # No entry fits: keep the top-ranked one so the block never goes
        # silent. It exceeds *cap*; ``truncate_explicit_lessons`` shortens it
        # for a caller that needs the block to fit.
        selected = ranked[:1]
    injection_receipts.note_recalled_lessons(selected)
    memory_usage.note_lessons(store, selected)
    return render(selected)


def _renderable_entries(
    lesson_rows: list[dict], project_dir: str | Path | None
) -> list[tuple[dict, str]]:
    """``(row, text)`` for every row that renders and is in scope for *project_dir*."""
    # The rendered text and scope are pure functions of the stored row, and
    # deriving them (JSON decode plus the volatile-fact regexes) is most of a
    # warm render. Memoize them only when the whole population fits the memo:
    # a repeated scan wider than an LRU bound has a hit rate of exactly zero.
    render = (
        _lesson_render_fields
        if len(lesson_rows) <= _LESSON_RENDER_CACHE_SIZE
        else _lesson_render_fields.__wrapped__
    )
    entries: list[tuple[dict, str]] = []
    for row in lesson_rows:
        rendered = render(row["key"], row["value_json"])
        if rendered is None:
            # One unreadable row must not fail every context build; the key
            # names the row to repair, the value is left out of the log.
            logger.warning("Skipping lesson %r: stored value_json does not decode", row["key"])
            continue
        text, scope = rendered
        if not text:
            continue
        if scope and not project_scope_satisfied(scope, project_dir):
            continue
        entries.append((row, text))
    return entries


#: Entries in the lesson render memo. Keyed by ``(key, value_json)``; an entry
#: retains only the rendered text and scope, so the bound is in rows.
_LESSON_RENDER_CACHE_SIZE = 16_384


@functools.lru_cache(maxsize=_LESSON_RENDER_CACHE_SIZE)
def _lesson_render_fields(key: str, value_json: object) -> tuple[str, str | None] | None:
    """``(text, scope)`` for one stored lesson, or ``None`` when it does not decode."""
    decoded = decode_lesson_value(value_json)
    if decoded is UNREADABLE:
        return None
    text = _renderable_lesson_text(decoded, key)
    if not text:
        return ("", None)
    return (text, _lesson_scope(decoded))


@functools.lru_cache(maxsize=_LESSON_RENDER_CACHE_SIZE)
def _stored_lesson_applies(value_json: str) -> str:
    """The authored tier of one stored lesson value, memoised per stored text.

    Only rows that already decoded for the render memo reach the tier split, and
    the tier is a pure function of the stored text, so the text itself is the key:
    a row whose value changes hashes to a different entry. An entry keeps the tier
    string alone, never the decoded value a caller could change.
    """
    return _lesson_applies(json.loads(value_json))


#: Longest text the startup scrub memo keeps: a rule and a NOT-clause at the write
#: cap, joined. A longer text (a migrated or hand-edited row) is scrubbed on every
#: render instead, so the memo's row bound also bounds what it holds.
_STARTUP_SCRUB_MEMO_CHARS = 2 * MAX_SHORT_STRING + len(_LESSON_NEGATIVE_SEP)


def _scrub_startup_lesson(text: str) -> str:
    from kiro_crew.context_assembly.markers import _MULTIBYTE_TABLE, _scrub_turn_lesson

    scrubbed = _scrub_turn_lesson(text)
    # The scrub ends with the punctuation fold ``build_message`` gives the whole
    # message, so a scrubbed lesson reaches the model as it would have anyway.
    return text if scrubbed == text.translate(_MULTIBYTE_TABLE) else scrubbed


# Keyed on the text, of which the scrub is a pure function.
_memoised_startup_scrub = functools.lru_cache(maxsize=_LESSON_RENDER_CACHE_SIZE)(
    _scrub_startup_lesson
)


def startup_lesson_text(text: str, *, memo: bool = True) -> str:
    """One lesson's text as the session-start and post-compaction blocks place it.

    The per-message scrub (``_scrub_turn_lesson``), so a stored lesson cannot close
    its frame or open another one in these blocks either. A lesson the scrub leaves
    alone is returned as stored: the scrub also folds punctuation, which no marker
    needs. ``_ShownLessons.shown`` finds a lesson in these blocks by this text.
    """
    if memo and len(text) <= _STARTUP_SCRUB_MEMO_CHARS:
        return _memoised_startup_scrub(text)
    return _scrub_startup_lesson(text)


def startup_lesson_entries(entries: Sequence[tuple[object, str]]) -> list[tuple[object, str]]:
    """*entries* (``(row, text)`` pairs) with each text made safe for a startup block."""
    # Same width guard as the render memo: a pass wider than the memo cannot hit it.
    memo = len(entries) <= _LESSON_RENDER_CACHE_SIZE
    return [(row, startup_lesson_text(text, memo=memo)) for row, text in entries]


#: Request words in ``lesson_keywords``' stop list and words of two letters or
#: fewer are ignored, except a two-character dense-script word such as a
#: two-syllable Hangul word (``text_scoring._is_selective_keyword``); a word
#: holding CJK text adds its pieces under the same rule and its two-character
#: pairs. Each remaining request word is matched once through its stem. A
#: follow-up message earns a lesson only when they share at least
#: ``_TURN_LESSON_TERMS`` distinct stems that are each rare: found in at most
#: ``_TURN_LESSON_RARITY`` of the N stored lessons, and never fewer than one, so
#: a small store still admits a lesson through words no other lesson carries.
#: Rarity is a count of distinct stems, not a sum of their weights: a sum lets
#: one word found in a single lesson admit it alone, and lets a store of a few
#: hundred lessons count an ordinary word as rare. One shared CJK run of three
#: or more characters is two pairs, so it can admit a lesson alone.
_TURN_LESSON_TERMS = 2
_TURN_LESSON_RARITY = 0.01


def turn_lessons(
    store: VectorMemoryStore,
    query_text: str,
    *,
    shown: Callable[[str], bool],
    project_dir: str | Path | None = None,
    max_rows: int,
    max_chars: int,
    render_lesson: Callable[[str], str] | None = None,
    facts: dict[str, dict[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """``(key, text)`` of the lessons a follow-up message should add, best first.

    Every eligible, in-scope lesson is a candidate, rules and findings alike,
    except those *shown* reports as already in the session. Request words in
    ``lesson_keywords``' stop list and words of two letters or fewer are ignored,
    except a two-character dense-script word such as a two-syllable Hangul word
    (``text_scoring._is_selective_keyword``); a word holding CJK text adds its
    pieces under the same rule and every two-character pair (``split_cjk_word``),
    as the lesson side does.
    Each remaining request word is matched once, through its stem. A lesson is
    admitted only when it shares at least ``_TURN_LESSON_TERMS`` distinct stems
    with the message, each found in at most ``_TURN_LESSON_RARITY`` of the stored
    lessons (and never fewer than one lesson); admitted lessons are ordered by
    the summed rarity weight of every shared stem over the square root of their
    length, the startup order, and taken while their rendered forms fit
    *max_rows* and *max_chars*. A lesson too long for the room left is skipped,
    not a stop. No embedding is spent.

    *facts*, when given, is filled with :func:`lesson_trace_facts` of each chosen
    lesson, by key.
    """
    if not query_text.strip() or max_rows <= 0:
        return []
    with store._db_lock:
        lesson_rows = store._eligible_rows(store.get_lessons(), "directive")
    entries = _renderable_entries(lesson_rows, project_dir)
    if not entries:
        return []
    lowered = query_text.lower()
    query_words = store._lesson_keywords(lowered)
    for word in re.split(r"\W+", lowered):
        pieces, pairs = split_cjk_word(word)
        query_words |= store._lesson_keywords(" ".join(pieces)) | pairs
        query_words |= {
            piece
            for piece in pieces
            if len(piece) == 2 and _text_scoring._is_selective_keyword(piece)
        }
    query_stems = {_stem_one(word) for word in query_words}
    row_tokens = _text_scoring._row_stem_tokens_for_scan(len(entries))
    shared_by_row, sizes, document_frequency = _shared_lesson_stems(
        entries, query_stems, row_tokens
    )
    rows = len(entries)
    rare_stems = {
        stem
        for stem, count in document_frequency.items()
        if count <= max(1, _TURN_LESSON_RARITY * rows)
    }
    weight = _rarity_weights(rows, document_frequency)
    admitted = [
        (sum(weight[stem] for stem in shared) / math.sqrt(sizes[index]), index)
        for index, shared in enumerate(shared_by_row)
        if len(shared & rare_stems) >= _TURN_LESSON_TERMS and not shown(entries[index][1])
    ]
    # Stable, so equal scores keep the stored newest-first order.
    admitted.sort(key=lambda pair: -pair[0])
    chosen: list[tuple[str, str]] = []
    used = 0
    for _, index in admitted:
        if len(chosen) == max_rows:
            break
        row, text = entries[index]
        rendered = render_lesson(text) if render_lesson is not None else text
        size = len(rendered) + 3  # "- " prefix and newline
        if used + size > max_chars:
            continue
        chosen.append((row["key"], text))
        if facts is not None:
            facts[row["key"]] = lesson_trace_facts(row)
        used += size
    return chosen


def lesson_trace_facts(row: dict) -> dict[str, str]:
    """A lesson row's ``tier``, ``source`` and ``created_at``, for a receipt; never its text.

    ``tier`` is the authored ``applies`` value, ``unstated`` for a structured row
    without one, or ``legacy`` for a row stored as a plain string. ``source`` is
    the row's writer label (``user_explicit``, ``consolidation``, ...).
    """
    decoded = decode_lesson_value(row.get("value_json") or "")
    if isinstance(decoded, dict):
        tier = authored_lesson_applies(decoded.get("applies")) or LESSON_APPLIES_UNSTATED
    else:
        tier = "legacy"
    return {
        "tier": tier,
        "source": str(row.get("source") or ""),
        "created_at": str(row.get("created_at") or ""),
    }


_EXPLICIT_LESSONS_FOOTER = "[End of learned corrections]\n"
LESSON_TRUNCATION_MARKER = "… [truncated]"


def truncate_explicit_lessons(block: str, cap: int) -> str:
    """Shorten an over-cap explicit lessons block so it fits *cap*.

    The explicit renderer exceeds its cap only when no entry fits, and then it
    carries exactly one lesson, so the body is a single ``- `` line between the
    header and the footer. That lesson's text is cut and marked; the header and
    its shown/omitted counts stay as rendered. Returns ``""`` when the frame and
    marker alone leave no room for any of the text.
    """
    if len(block) <= cap:
        return block
    body_start = block.index("]\n- ") + len("]\n- ")
    tail = "\n" + _EXPLICIT_LESSONS_FOOTER
    room = cap - body_start - len(tail) - len(LESSON_TRUNCATION_MARKER)
    if room < 1:
        return ""
    text = block[body_start : len(block) - len(tail)]
    return block[:body_start] + text[:room] + LESSON_TRUNCATION_MARKER + tail


def startup_lesson_query(store: VectorMemoryStore, query_text: str) -> _RecallQuery:
    """Embed a session's first message once, for ranking its startup lessons.

    The prompt builder calls this only when the same build already embeds that
    message for the activity block, so the shared embed cache normally answers
    it without a second inference; an entry evicted in between is embedded
    again under the same build deadline. The prompt builder hands the result to
    every render of the lessons block, so a render repeated to fit the
    protected ceiling reuses it too. The query carries the space it was
    embedded in, as ``recall`` does, so ``get_lessons_context`` can tell a
    vector from a different space than the stored rows and rank keyword-only
    instead.

    No text, no embedder, a missed deadline, or a store read failure returns a
    query with no vector, which ranks lexically: a failed embed never fails the
    prompt build, and a store that cannot be read still fails where the render
    reads it.
    """
    from kiro_crew import vector_memory  # circular import: sqlite3 is a facade seam

    if not query_text.strip() or not store.embed_fn:
        # No embedder bound: the activity block embedded nothing either (it
        # checks ``embed_fn`` the same way), and ``_try_embed``'s lazy rebind
        # would load a model on the first turn. Rank lexically instead.
        return _RecallQuery(None, None, None)
    try:
        with store._db_lock:
            generation = store._space_generation
            signature = store.recorded_embedding_space()
        vector = store._try_embed(query_text, PRIORITY_INTERACTIVE, query=True)
    except (OSError, ValueError, RuntimeError, vector_memory.sqlite3.Error):
        logger.debug("startup lesson query embed skipped", exc_info=True)
        return _RecallQuery(None, None, None)
    if not vector:
        return _RecallQuery(None, None, None)
    return _RecallQuery(vector, generation, signature)


def rank_lessons(
    store: VectorMemoryStore,
    entries: list[tuple[dict, str]],
    query_text: str,
    *,
    recall_query: _RecallQuery | None = None,
) -> list[tuple[dict, str]]:
    """Order *entries* by hybrid relevance to *query_text*, most relevant first.

    Stored ``embedding`` blobs are reused, so this costs one embed for the
    query rather than one per lesson. The sort is stable and *entries*
    arrives newest-first, so equal scores keep recency order and a query
    that matches nothing degrades to plain recency.

    One keyword measure serves both cases: the rarity-weighted overlap of
    :func:`_lexical_lesson_scores`. A query with no vector -- a startup render
    whose first message was not embedded, and any recall whose embed is
    unavailable -- is ordered by that score alone.

    With a query vector, every row takes that same score, scaled by
    :func:`_keyword_half_scale` and capped at 1.0, as its keyword
    half, and its vector term is the cosine clamped at 0: a row with no stored
    vector comparable with the query's, or at a cosine at or below 0, has a
    vector term of 0. Two consequences follow from one measure. Within one
    ranking a row's keyword half does not depend on its own cosine, so a row
    whose cosine rises above 0 can only score higher than it did at 0; across
    the two branches only the ORDER is comparable, since the no-vector branch
    ranks on the unscaled overlap and this one on the 0.6/0.4 hybrid of its
    scaled form. And the rows the vector cannot rank keep exactly the order
    they have with no vector, including where two of them saturate the keyword
    half, since the tie-break below is that same score -- so the first row an
    embedding backfill reaches does not reshuffle the rows behind it.

    The capped overlap count the semantic scan uses as its keyword half is not
    used here: it reaches 1.0 at ten shared tokens, which a long first message
    clears against most stored rules, so it would leave the keyword half a
    near-constant offset for them and rank them on the vector term alone.

    Rows whose hybrid scores tie exactly are ordered by the rarity-weighted
    lexical score before recency; rows still tied after it keep the caller's
    newest-first order.
    """
    request_words = _lesson_words(query_text.lower())
    if recall_query is not None:
        query_emb = recall_query.vector
    elif store.embed_fn:
        query_emb = store._try_embed(query_text, PRIORITY_INTERACTIVE, query=True)
    else:
        query_emb = None
    # Same row-side derivation, and the same width rule, as the semantic scan:
    # a lesson's tokens depend only on its own rendered text, and only a pass
    # that fits the cache can hit it.
    row_tokens = _text_scoring._row_stem_tokens_for_scan(len(entries))
    lexical_query_words = {_stem_one(word) for word in request_words}
    lexical, row_words = _lexical_lesson_scores(entries, lexical_query_words, row_tokens)
    # The scorer answers 0.0 for a row with no stored vector or one of another
    # width, and a negative cosine is no signal, so the clamp leaves every row
    # the vector cannot rank at 0.0.
    vectors: list[float] = []
    if query_emb:
        similarity = store._stored_similarity_scorer(query_emb)
        vectors = [max(0.0, similarity(row)) for row, _ in entries]
    if not any(vectors):
        # No query vector, or a vector that favours no row: the lexical order.
        # ``sorted`` is stable, so equal scores -- including every zero-overlap
        # row -- keep the caller's newest-first order.
        order = sorted(range(len(entries)), key=lambda index: -lexical[index])
        return [entries[index] for index in order]
    # One keyword measure for every row, with a vector or without one: the
    # rarity-weighted overlap above, scaled by _keyword_half_scale so one
    # maximally rare shared word in a row of the store's median length adds 0.1
    # to the keyword half, and capped at 1.0. The capped overlap count cannot
    # serve here: it saturates at ten shared tokens, which a long first message
    # clears against most rows (measured on an 897-rule store with each rule's
    # own text as the request: the median row with any overlap sat AT the cap
    # and 64% of them did; a six-word request put none there), leaving the
    # keyword half a near-constant 0.4 offset rather than a measure. Only the
    # rendered text is matched: a lesson key is ``lesson.<md5hash>``, which
    # carries no words, so there is no key term to weight here the way
    # get_semantic_context() weights its own.
    keyword_scale = _keyword_half_scale(len(entries), row_words)
    scored = [
        _text_scoring._hybrid_score(
            min(1.0, lexical[index] * keyword_scale),
            vectors[index],
            query_has_vector=True,
        )
        for index in range(len(entries))
    ]
    # An exact tie on the hybrid score is broken by the rarity-weighted lexical
    # score before recency. ``sorted`` is stable: rows tied on both keep the
    # caller's newest-first order.
    order = sorted(range(len(entries)), key=lambda index: (-scored[index], -lexical[index]))
    return [entries[index] for index in order]


def _lexical_lesson_scores(
    entries: list[tuple[dict, str]],
    query_words: set[str],
    row_tokens: Callable[[str], frozenset[str]],
) -> tuple[list[float], list[int]]:
    """Score each entry's words against the request's: one float per entry, and its length.

    Each shared token is weighted by how rare it is among *entries*
    (``log((N + 1) / (df + 0.5))``), and the sum is divided by the square root
    of the row's number of distinct words. That number is returned beside the
    scores, one per entry, for :func:`_keyword_half_scale`.

    The capped overlap count the semantic scan uses as its keyword half,
    ``_keyword_score``, is not used here: it saturates at ten shared tokens, which
    a long first message clears against most stored rules, so it would tie them at
    the top and the stable sort would return newest-first. A distinctive term
    counts for far more than a common one; a token carried by nearly every row
    weighs close to nothing (about ``0.5 / N``). The length factor discounts
    incidental overlap in a long row, the same correction
    ``history_search.search_sessions`` makes for long sessions.

    Every weight is positive, since ``df <= N``, so any overlap still outranks
    none: ordering is unchanged for a zero-overlap row, and the findings tier's
    admission test (``any_lesson_overlap``) still agrees with this ranking.
    """
    masses, sizes = _lexical_lesson_weights(entries, query_words, row_tokens)
    scores = [mass / math.sqrt(size) if mass else 0.0 for mass, size in zip(masses, sizes)]
    return scores, sizes


def _lexical_lesson_weights(
    entries: list[tuple[dict, str]],
    query_words: set[str],
    row_tokens: Callable[[str], frozenset[str]],
) -> tuple[list[float], list[int]]:
    """Per entry, the summed rarity weight of its tokens in *query_words*, and its length.

    Rarity is ``log((N + 1) / (df + 0.5))`` over *entries*. Document frequency
    is counted only for tokens the request carries, over row token sets
    ``row_tokens`` already memoises, so no row is re-stemmed. A row's length is
    its number of distinct words, CJK parts included, so an inflection does not
    make it look longer.
    """
    shared_by_row, sizes, document_frequency = _shared_lesson_stems(
        entries, query_words, row_tokens
    )
    weight = _rarity_weights(len(entries), document_frequency)
    return [sum(weight[token] for token in shared) for shared in shared_by_row], sizes


def _shared_lesson_stems(
    entries: list[tuple[dict, str]],
    query_words: set[str],
    row_tokens: Callable[[str], frozenset[str]],
) -> tuple[list[frozenset[str]], list[int], dict[str, int]]:
    """Per entry, its tokens in *query_words* and its number of distinct words; and,
    for each such token, the number of entries carrying it."""
    shared_by_row: list[frozenset[str]] = []
    sizes: list[int] = []
    document_frequency: dict[str, int] = {}
    row_parts = _cjk_parts_reader(row_tokens)
    for _, text in entries:
        normalized_text = text.lower()
        parts = row_parts(normalized_text)
        tokens = _lesson_row_tokens(row_tokens(normalized_text), parts)
        shared = tokens & query_words
        shared_by_row.append(shared)
        if parts:
            # shortcut: a row with CJK parts still counts per call, because the
            # memo's count holds only its ``\w+`` words; memoise the union if
            # CJK-heavy stores show up in the ranking profile.
            sizes.append(len(set(re.findall(r"\w+", normalized_text)) | parts))
        else:
            # No parts: ``tokens`` is the row tokenizer's own result, which carries
            # the count whether or not the scan fits the memo.
            sizes.append(_text_scoring._row_distinct_words(tokens, normalized_text))
        for token in shared:
            document_frequency[token] = document_frequency.get(token, 0) + 1
    return shared_by_row, sizes, document_frequency


def _rarity_weight(rows: int, count: int) -> float:
    """``log((rows + 1) / (count + 0.5))``: one token's weight at document frequency *count*.

    ``count=1`` is the heaviest a token can weigh -- carried by one of *rows*
    rows -- which is the reference :func:`_keyword_half_scale` divides by, so the
    keyword half's scale does not grow with the number of rows ranked.
    """
    return math.log((rows + 1) / (count + 0.5))


#: What one maximally rare shared word adds to the keyword half of a row of the
#: store's median length: the 0.1 one shared token adds under the capped count.
_RARE_WORD_KEYWORD_HALF = 0.1


def _keyword_half_scale(rows: int, row_words: list[int]) -> float:
    """The factor that turns a row's rarity-weighted overlap into its keyword half.

    The overlap divides a row's summed weight by the square root of its number
    of distinct words, so one shared word counts for more in a short row than in
    a long one. Scaled by the heaviest weight alone, it would count for more in a
    store of short rules than in a store of long ones too: one maximally rare
    word would fill ``1 / sqrt(size)`` of the half, 0.28 of it in a 13-word row
    and 0.12 in a 65-word one. In a small store of short rules a function word
    such as ``use`` is carried by one or two rows and weighs as a rare word, so
    that share would let one incidental match outrank a rule with a clearly
    closer cosine (measured on a real store's rules cut to their first sentence,
    40 rows at a time: for requests sharing no word with the right rule, it ranks
    first 17.8% of the time scaled that way and 29.4% with this scale).

    Measuring length against the store's median row makes one maximally rare
    word in a median-length row worth ``_RARE_WORD_KEYWORD_HALF`` in any store; a
    longer row still takes less per word and a shorter one more. The factor is
    the same for every row of one ranking, so it never reorders the rows the
    vector cannot rank.
    """
    median_words = statistics.median(row_words)
    return _RARE_WORD_KEYWORD_HALF * math.sqrt(median_words) / _rarity_weight(rows, 1)


def _rarity_weights(rows: int, document_frequency: dict[str, int]) -> dict[str, float]:
    """``log((N + 1) / (df + 0.5))`` per token: the fewer of the *rows* carry it, the heavier."""
    return {token: _rarity_weight(rows, count) for token, count in document_frequency.items()}


def any_lesson_overlap(
    store: VectorMemoryStore,
    entries: list[tuple[dict, str]],
    query_text: str,
    *,
    significant: bool = False,
) -> bool:
    """Whether ANY entry shares a stemmed word with *query_text*.

    With *significant*, only the request words
    ``text_scoring._is_selective_keyword`` accepts (3 or more characters, or a
    dense-script pair) are stemmed and compared. It filters this function's own
    words, so its matches are a subset of the default ones.

    The admission test for the findings tier deliberately uses the broader
    surface-plus-stem request set, while lexical ranking uses one stem per request
    word. Any overlap found by ranking is therefore admitted, without letting an
    exact inflection count twice in the ranking. This is not the shared unstemmed
    helper the JSONL store uses: stemming matches strictly more, so borrowing that
    answer would discard this store's stem-only hits.

    Only the KEYWORD half is consulted, even when the startup path hands
    ``_rank_lessons`` a query vector: the vector then orders the findings, but
    a vector scores every row against every request, so admitting on it would
    need a similarity floor this store has not calibrated. When no finding
    shares a word with the request the tier stays withheld, even if the vector
    favours one, and its notice says how to reach them.
    """
    if not entries or not query_text.strip():
        return False
    lowered = query_text.lower()
    words = _lesson_words(lowered)
    if significant:
        words = {w for w in words if _text_scoring._is_selective_keyword(w)}
    query_words = _text_scoring._stem_words(words)
    if not query_words:
        return False
    row_tokens = _text_scoring._row_stem_tokens_for_scan(len(entries))
    row_parts = _cjk_parts_reader(row_tokens)
    return any(
        query_words & _lesson_row_tokens(row_tokens(row_text), row_parts(row_text))
        for row_text in (text.lower() for _, text in entries)
    )
