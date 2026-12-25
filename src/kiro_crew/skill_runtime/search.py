"""Scoped search and explicit activation of skills.

Ranks a query over metadata and bodies (the term index first, bounded direct
reads for the rest), serves an exact key while a first walk is still running, and
resolves ``$skillname`` tokens. The available set itself
(``SkillsLoader.scoped_skills``) and exact reads (``read_scoped_skill``) live in
``kiro_crew.skills_selection`` and ``kiro_crew.skills_body_reads``, with the other
``repo_scope`` gate sites.
"""

from __future__ import annotations

import logging
import math
import re
import time
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Mapping, NamedTuple

from kiro_crew.skill_runtime import catalog as _catalog
from kiro_crew.skill_runtime import listing as _listing

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader

logger = logging.getLogger("kiro_crew.skills")

#: Wall-clock seconds one search may spend indexing changed bodies, and again on
#: direct reads; bodies left over are reported as an incomplete answer.
_BODY_WORK_BUDGET_SECS = 0.25


class SkillSearchReport(NamedTuple):
    """One search's answer, and whether that answer may be missing matches.

    ``incomplete`` belongs to the call that produced it. The loader and its term
    index are shared by every concurrent search in the gateway, so a flag kept on
    either would be overwritten by whichever search finished last.
    """

    matches: list[dict]
    incomplete: bool


def _body_term_hits(content: str, terms: Iterable[str]) -> int:
    """How many of *terms* the body carries, by the SAME rule the index uses.

    Tokenized, then prefix-matched per token, because the persisted index answers
    that way: it stores `recall_terms` output and matches a query term against
    stored terms it prefixes. A plain substring scan here would score the two paths
    differently, so whether a skill ranked at all would depend on which path
    answered for it -- and both can answer inside ONE search, since the index hands
    individual keys back for a direct read.

    Concretely, substring scoring let `rollback` match a body whose only occurrence
    is inside `scrollback`; the index calls that a near miss, and so does this.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    body_terms = sk.recall_terms(content)
    if not body_terms:
        return 0
    return sum(1 for term in terms if any(bt.startswith(term) for bt in body_terms))


def _body_hits(
    loader: SkillsLoader,
    skills: list[dict],
    terms: Iterable[str],
    live_keys: list[str],
    project_dir: str | Path | None,
) -> dict[str, int]:
    hits, _incomplete = loader._body_matches(skills, terms, live_keys, project_dir)
    return {key: len(matched) for key, matched in hits.items()}


def _body_matches(
    loader: SkillsLoader,
    skills: list[dict],
    terms: Iterable[str],
    live_keys: list[str],
    project_dir: str | Path | None,
) -> tuple[dict[str, set[str]], bool]:
    """Refresh once per query, with bounded work and explicit incomplete recall.

    Returns the hits and whether this call left bodies unread.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.skills_body_reads import reads_are_not_loads

    terms = tuple(terms)
    hits: dict[str, set[str]] = {}
    incomplete = False
    unconfined = [s for s in skills if not s.get("confine_root")]
    fallback = [s for s in skills if s.get("confine_root")]
    indexed = None
    started = time.monotonic()
    if unconfined and loader._search_index is not None:
        # The index row id IS the path, not the key: scopes mapping different
        # copies of one key must not overwrite each other's entry.
        key_of = {str(s.get("path", "")): str(s["key"]) for s in unconfined}
        rows = []
        for skill in unconfined:
            path = str(skill.get("path", ""))
            fingerprint = skill.get("fingerprint") or sk.body_fingerprint(path)
            if fingerprint:
                rows.append((path, path, fingerprint))
        # A scoped query cannot evict the other agents' persistent entries.
        outcome = loader._search_index.sync(
            rows,
            budget_seconds=_BODY_WORK_BUDGET_SECS,
            canonical_roots={
                str(s.get("path", "")): str(s["mapping_root"])
                for s in unconfined
                if s.get("mapping_root")
            },
        )
        if outcome is not None:
            deferred, pending = outcome
            answered = [path for path in key_of if path not in deferred]
            matches = loader._search_index.body_matches(answered, terms)
            if matches is not None:
                indexed = {key_of[path]: found for path, found in matches.items()}
                # Pending bodies are unread only on this branch: without index
                # hits every unconfined body joins the direct read below.
                incomplete = bool(pending)
                fallback += [
                    s
                    for s in unconfined
                    if str(s.get("path", "")) in deferred and str(s.get("path", "")) not in pending
                ]
    logger.debug("skill body index refresh/query: %.2fms", (time.monotonic() - started) * 1000)
    if indexed is None:
        fallback += unconfined
    else:
        hits.update(indexed)
    deadline = time.monotonic() + _BODY_WORK_BUDGET_SECS
    for skill in fallback:
        if time.monotonic() >= deadline:
            incomplete = True
            break
        cap = sk.PROJECT_SKILL_BODY_CAP if skill.get("confine_root") else None
        if cap is not None and int(skill.get("size_bytes", 0)) > cap:
            continue
        # Read to match the terms; no skill is loaded for anyone.
        with reads_are_not_loads():
            if skill.get("mapping_root") is not None:
                body = loader._read_global_skill_text(
                    Path(skill["path"]), cap, canonical_root=skill.get("mapping_root")
                )
            else:
                body = loader.load_skill(str(skill["key"]), project_dir, max_bytes=cap)
        content = (body or "").lower()
        matched = {term for term in terms if _body_term_hits(content, [term])}
        if matched:
            hits[str(skill["key"])] = matched
    return hits, incomplete


def _rows_a_search_may_return(query: str, rows: list[dict]) -> list[dict]:
    """*rows* less each skill only the user may start that *query* does not name.

    *query* names a skill when it is its name, its key or the ``$`` token that starts it in
    chat, with at most one word "skill" before or after it, and nothing else.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    words = query.split()
    # As typed first: a skill's own name may hold the word.
    spellings = [words]
    if words and words[-1].casefold() == "skill":
        spellings.append(words[:-1])
    if words and words[0].casefold() == "skill":
        spellings.append(words[1:])
    for spelled in map(" ".join, spellings):
        token = sk._DOLLAR_SKILL_PATTERN.fullmatch(spelled)
        if token:
            named = dollar_lookup(rows)(token.group(1))
            return [r for r in rows if not r.get("user_only") or r["key"] == named]
        folded = spelled.casefold()
        # The closest reading that any skill answers to decides, so a skill of that very
        # name is not outranked by one whose folder is called so.
        for asked, answers in (
            (spelled, lambda row: str(row["key"])),
            (folded, lambda row: str(row["key"]).casefold()),
            # Spaces as the query has them, and as the startup list shows the name.
            (folded, lambda row: " ".join(str(row["name"]).split()).casefold()),
            (folded, lambda row: str(row["key"]).casefold().rsplit("/", 1)[-1]),
        ):
            if any(answers(row) == asked for row in rows):
                return [r for r in rows if not r.get("user_only") or answers(r) == asked]
    return [row for row in rows if not row.get("user_only")]


def _exact_read_while_building(
    loader: SkillsLoader,
    key: str,
    only: list[str] | None,
    project_dir: str | Path | None,
    max_bytes: int,
    refusal_reasons: list[str] | None = None,
) -> str | None:
    """Serve a COMPLETE key during an unfinished first walk, or ``None``.

    A cold catalog cannot answer "does this skill exist", so without this an
    exact read on a machine's first run reports a skill that is right there as
    absent. Only reachable while :meth:`catalog_status` says ``building``: once
    the enumeration exists it is the authority, and a second resolution path
    running alongside it is how the two drift apart.

    *key* is never treated as a path. ``_safe_name`` rejects anything that is not
    a plain catalog key, and the candidate is composed from a root this loader
    already owns, so ``../`` reaches nothing. The complete key is required and
    matched namespace-first — ``team-b/review`` composes only
    ``<root>/team-b/review/SKILL.md`` and can never resolve ``team-a/review``.

    Every live gate still applies: the mapping must admit the candidate, a
    disabled app's skill stays hidden, the caller re-checks ``repo_scope``, and
    the body itself is read through :meth:`load_skill`'s fenced readers. The one
    thing withheld is the confined project tier, whose containment is only
    knowable from the enumeration — a project skill therefore waits for the walk
    rather than being read through a path this method composed.
    """
    if loader.catalog_status(project_dir) != "building" or not loader._safe_name(key):
        return None
    disabled_apps = loader._get_disabled_app_names()
    loader_roots = [loader._dir, *loader._extra_paths]
    for root in loader_roots:
        candidate = root / key / "SKILL.md"
        if not candidate.is_file():
            continue
        # Only the first root's copy is served here, because the body below is
        # read by key and a key read returns that copy. A mapping that names a
        # lower root's copy is refused until the walk can serve it by path.
        if only is None and loader._agent_owned_path(candidate):
            # A session that maps nothing does not take another agent's own skills;
            # a copy elsewhere is served once the walk can tell (``_agent_owned_keys``).
            return None
        if only is not None:
            globs = _catalog._with_canonical_globs(only, project_dir)
            if not (
                _catalog._matches_any(str(candidate), globs)
                or _catalog._alias_matches(candidate, globs, loader_roots)
            ):
                return None
        row = (key, candidate, None)
        released_apps = _catalog._get_released_app_names(loader, [row])
        if _catalog._hidden_by_app(loader, row, disabled_apps, released_apps):
            return None
        return loader.load_skill(
            key, project_dir, max_bytes=max_bytes, refusal_reasons=refusal_reasons
        )
    return None


def search_skills_report(
    loader: SkillsLoader,
    query: str,
    limit: int = 20,
    *,
    project_dir: str | Path | None = None,
    only: list[str] | None = None,
    offset: int = 0,
    browse: bool = False,
) -> SkillSearchReport:
    """Rank total query coverage before rarity, metadata preference and usage.

    Partial matches remain available, with stable full keys and pagination.
    An empty browse request lists the complete resolved scope in key order.
    ``incomplete`` says this answer may be missing matches: an unfinished first
    walk, or body work this call's budget left undone.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    rows = loader.scoped_skills(project_dir=project_dir, only=only)
    # An unfinished first walk is the other way this answer can be partial, and
    # the caller cannot tell it from "no match" without being told: `incomplete`
    # already travels to the MCP tool and the dashboard, so the existing signal
    # carries it rather than a second one.
    building = loader.catalog_status(project_dir) == "building"
    offset = max(0, offset)
    if browse:
        return SkillSearchReport(
            sorted(rows, key=lambda s: str(s["key"]))[offset : offset + limit], building
        )
    # A skill only the user may start answers a search that names it, and no other. It
    # then comes first, whatever its words score: a name can be one letter or a stop word.
    # Filtered before the copies collapse, so either copy's key finds it.
    rows = _listing._dedupe_identical_skills(_rows_a_search_may_return(query or "", rows))
    terms = sorted(sk.recall_terms((query or "").strip().lower()))
    if not terms:
        named = [row for row in rows if row.get("user_only")]
        return SkillSearchReport(named[offset : offset + limit], building)
    # Ask every term across both surfaces: a metadata hit must not suppress
    # the other query words found only in the procedure.
    matched: dict[str, set[str]] = {}
    meta_counts: dict[str, int] = {}
    frequencies: dict[str, int] = {}
    live = [str(s["key"]) for s in rows if not s.get("confine_root")]
    bodies, bodies_incomplete = loader._body_matches(rows, terms, live, project_dir)
    metadata = loader._search_index.metadata_matches(terms) if loader._search_index else None
    for row in rows:
        key = str(row["key"])
        if metadata is None or not row.get("metadata_indexed"):
            vocabulary = sk.recall_terms(f"{key} {row['name']} {row['description']}".lower())
            meta_hits = {t for t in terms if any(word.startswith(t) for word in vocabulary)}
        else:
            meta_hits = metadata.get(str(row["path"]), set())
        hits = meta_hits | bodies.get(key, set())
        if hits:
            matched[key] = hits
            meta_counts[key] = len(meta_hits)
            for term in hits:
                frequencies[term] = frequencies.get(term, 0) + 1

    def rank(row: dict) -> tuple:
        key = str(row["key"])
        hits = matched.get(key, set())
        rarity = sum(math.log1p(len(rows) / max(1, frequencies[t])) for t in hits)
        usage = loader._usage.score(key)[0] if loader._usage else 0.0
        return (
            not row.get("user_only"),
            -len(hits),
            -rarity,
            -meta_counts.get(key, 0),
            -usage,
            key,
        )

    candidates = [s for s in rows if s.get("user_only") or str(s["key"]) in matched]
    return SkillSearchReport(
        sorted(candidates, key=rank)[offset : offset + limit], building or bodies_incomplete
    )


def resolve_dollar_skills(
    loader: SkillsLoader,
    text: str,
    project_dir: str | Path | None = None,
    *,
    only: list[str] | None = None,
) -> list[tuple[str, str, str]]:
    """Resolve ``$skillname`` tokens in *text* to loadable skills.

    Scans *text* for ``$token`` occurrences (anywhere, multiple allowed) and
    matches a qualified token against its complete key first. An unqualified
    token matches a unique last path segment of an enumerated skill key — so ``$oncall-handover`` resolves the skill whose key is
    ``WorkforceEmploymentKnowledgeBase/oncall-handover`` — or, where no key ends in
    it, a unique frontmatter ``name``: ``$grill-me`` resolves
    ``skillsh/grill-me-37f560ce3a1f``. Matching is case-insensitive on both.

    Security (per input-validation guidance): this is allowlist-only. The
    token is *matched against* the vetted, already-enumerated skill set
    ``scoped_skills()`` returns — no filesystem path is ever built from the raw
    token. A token like ``$../../etc/passwd`` simply matches nothing. Content
    is loaded through ``read_scoped_skill``, which reads an exact catalog key
    (an ordinary row through ``load_skill``, with its ``_safe_name`` +
    ``validate_file_path`` + sensitive-path gating), and frontmatter is
    stripped before return.

    Returns a list of ``(token, key, stripped_body)`` tuples — one per
    distinct resolved skill, in first-appearance order, deduped, and capped at
    ``_MAX_DOLLAR_SKILLS``. Unknown tokens are silently skipped (left literal by
    the caller). Returns an empty list if *text* has no resolvable tokens.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if not text or "$" not in text:
        return []

    rows = loader.scoped_skills(project_dir=project_dir, only=only)
    key_of = dollar_lookup(rows)
    resolved: list[tuple[str, str, str]] = []
    seen_names: set[str] = set()
    for match in whole_tokens(sk._DOLLAR_SKILL_PATTERN, text):
        token = match.group(1)
        matched = key_of(token)
        if matched is None or matched in seen_names:
            continue
        content = loader.read_scoped_skill(matched, only=only, project_dir=project_dir)
        if content is None:
            continue
        seen_names.add(matched)
        resolved.append((token, matched, loader.strip_frontmatter(content)))
        loader._record_use(matched)
        if len(resolved) >= sk._MAX_DOLLAR_SKILLS:
            break
    return resolved


def dollar_lookup(rows: Iterable[Mapping[str, Any]]) -> Callable[[str], str | None]:
    """The key of the one skill in *rows* that a ``$`` token starts, or None."""
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    rows = list(rows)
    exact = {str(row["key"]) for row in rows}
    leaves: dict[str, list[str]] = {}
    for row in rows:
        name = str(row["key"])
        leaves.setdefault(name.rsplit("/", 1)[-1].casefold(), []).append(name)
    # A registry install's key ends in a digest, so nobody types its leaf: such a
    # skill also answers to its own name, where no key's leaf is that name. A name with
    # no letter does not count: ``$404`` is an amount.
    titled: dict[str, list[str]] = {}
    for row in rows:
        title = str(row["name"]).casefold()
        if title not in leaves and any(c.isalpha() for c in title):
            titled.setdefault(title, []).append(str(row["key"]))

    def key_of(token: str) -> str | None:
        if token in exact:
            return token
        choices = leaves.get(token.casefold()) or titled.get(token.casefold(), [])
        if choices:
            return choices[0] if len(choices) == 1 and "/" not in token else None
        # A built-in that moved or was renamed keeps answering to its old
        # name (a saved hook's `$prepare-pr`, an AGENTS.md line), but only
        # when no installed skill holds that name -- an ambiguous leaf
        # stays unresolved rather than quietly picking the built-in.
        moved = sk._RELOCATED_SKILLS.get(token, "")
        return moved if moved in exact else None

    return key_of


def dollar_startable(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    """The keys in *rows* that some ``$`` token starts: a name with a space or an
    accent has no token of its own, and a name two skills share starts neither."""
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    rows = list(rows)
    key_of = dollar_lookup(rows)
    startable: set[str] = set()
    for row in rows:
        key = str(row["key"])
        leaf = key.rsplit("/", 1)[-1]
        for token in (key, leaf.casefold(), str(row["name"]).casefold()):
            if sk._DOLLAR_SKILL_PATTERN.fullmatch(f"${token}") and key_of(token) == key:
                startable.add(key)
    return startable


def whole_tokens(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """The ``$skill`` tokens in *text* that are not just the start of a word.

    The pattern stops at a capital or an accent, so ``$planReview`` is not ``$plan``.
    An accent may be a mark of its own after a plain letter. A letter without case ends
    the token: Chinese puts no space after it.
    """

    for match in pattern.finditer(text):
        after = text[match.end() : match.end() + 1]
        if after.lower() == after.upper() and unicodedata.category(after or " ")[0] != "M":
            yield match


def has_dollar_candidate(text: str) -> bool:
    """True if *text* contains at least one ``$skill``-shaped token.

    Distinguishes a genuine (if unresolved) skill-invocation attempt from
    an incidental ``$`` (e.g. ``$5``, ``$42``, ``$PATH``, a bare ``$``). The
    caller uses this to decide whether an empty ``resolve_dollar_skills``
    result is worth a ``not_found`` audit event — keeps the regex the single
    source of truth instead of duplicating it in the caller.

    Note: the token charset is digit-led (so a skill like ``5whys`` works via
    ``$5whys``), which means a purely numeric ``$5`` *matches the regex*. A
    bare price is not a skill attempt, so we additionally require the matched
    token to contain at least one letter before counting it as a candidate.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if not text or "$" not in text:
        return False
    return any(
        any(c.isalpha() for c in m.group(1)) for m in whole_tokens(sk._DOLLAR_SKILL_PATTERN, text)
    )
