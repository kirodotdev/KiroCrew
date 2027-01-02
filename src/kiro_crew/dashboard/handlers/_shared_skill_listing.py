"""The installed-skills list the dashboard shows, with the agents that load each skill.

``collect_skills_blocking`` lists the Kiro and Kiro Crew skills, keeps one row per
skill file, annotates each row with the agents whose specs load it, and warns about
skills found outside the trusted roots.

Every read of the disk goes through ``_shared_skill_view``, or is noted there, so the
skills page can ask whether the rows still stand instead of listing again. What a new
read here adds must be noted the same way, before it is used. A file or folder that is there
and could not be read makes the rows ``unprovable``: they are shown once, because nothing
about it changes when it can be read again. Delivery counts are the one input that moves all
day by itself: ``current_skill_rows`` puts the present ones into rows already built, without
reading a file.

Served through :mod:`kiro_crew.dashboard.handlers._shared`, which callers and tests
import and patch; this module never imports it."""

from __future__ import annotations

import fnmatch
import logging
import os
import stat
import unicodedata
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from kiro_crew import skill_listing_version
from kiro_crew.agent_discovery import (
    expand_skill_uri,
    parsed_agent_specs,
    spec_cache_generation,
)
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.dashboard.handlers._shared_skill_catalog import (
    _resolved_path_is_sensitive,
    package_skill_catalog,
)
from kiro_crew.dashboard.handlers._shared_skill_roots import (
    _edition_skill_roots,
    resolved_skill_file,
    split_package_key,
)
from kiro_crew.dashboard.handlers._shared_skill_view import (
    listing_facts,
    listing_is_dir,
    listing_is_file,
    listing_lexists,
    listing_realpath,
    listing_resolve,
    listing_stat,
    listing_value,
    listing_verdict,
    one_listing_view,
)
from kiro_crew.dashboard.parsed_files import ParsedFiles
from kiro_crew.dashboard.view_facts import note_config_writes
from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter
from kiro_crew.gate_walk import one_walk
from kiro_crew.link_screen_memo import ancestor_link_memo
from kiro_crew.security import (
    gate_expands_spelling,
    is_sensitive_canonical_path,
    is_sensitive_path,
)
from kiro_crew.skill_trust import is_project_trusted as _is_project_trusted
from kiro_crew.skill_trust import trust_writes
from kiro_crew.skills import _with_canonical_globs

logger = logging.getLogger("kiro_crew.dashboard.handlers._shared")


# ── Kiro-cli native skills (~/.kiro/skills/, <project>/.kiro/skills/) ──


# Maximum SKILL.md content we'll read just to extract frontmatter description.
_KIRO_SKILL_FRONTMATTER_BYTES = 4096

#: ``(description, always)`` of each Kiro skill file, read again when the file changed.
_SKILL_HEADS: ParsedFiles[tuple[str, bool]] = ParsedFiles(max_bytes=4 << 20)


def _kiro_skill_roots(project_dir: Path | None = None) -> list[tuple[str, Path]]:
    """Return ``(label, path)`` pairs for the open-standard skill locations.

    label is one of: ``kiro-user``, ``kiro-org``, ``kiro-cloud``, ``kiro-workspace``.
    Used as the ``source`` field on listed skills so the UI can show provenance.
    ``kiro-org`` and ``kiro-cloud`` are the skills Kiro cloud syncs for the
    organization and the user (:mod:`kiro_crew.kiro_cloud_skills`).
    """
    from kiro_crew.kiro_cloud_skills import replica_skill_roots

    out: list[tuple[str, Path]] = []
    user_dir = Path.home() / ".kiro" / "skills"
    if listing_is_dir(user_dir) and not _skill_root_is_sensitive(user_dir):
        out.append(("kiro-user", user_dir))
    out.extend(listing_value(replica_skill_roots))
    if project_dir:
        ws_dir = project_dir / ".kiro" / "skills"
        if listing_is_dir(ws_dir) and not listing_value(partial(is_sensitive_path, str(ws_dir))):
            out.append(("kiro-workspace", ws_dir))
    return out


def _skill_root_is_sensitive(root: Path) -> bool:
    """The gate's verdict on the user skills root, asked from the listing's worker.

    The bounded gate judges the root as spelled and as resolved. Once its strict
    ``realpath`` completes, the canonical gate judges those same two inline, so a
    stall cooldown does not read as a match; the spelling is never asked about alone.
    A root the gate reads through ``~`` or a variable, one that does not fully
    resolve, or one whose ``realpath`` the gate would expand keeps
    :func:`is_sensitive_path`.
    """
    spelled = str(root)
    bounded = partial(is_sensitive_path, spelled)
    if gate_expands_spelling(spelled):
        return listing_value(bounded)
    try:
        resolved = str(listing_resolve(root, strict=True))
    except (OSError, RuntimeError):
        return listing_value(bounded)
    if gate_expands_spelling(resolved):
        return listing_value(bounded)
    return any(
        listing_verdict(path, partial(is_sensitive_canonical_path, path))
        for path in (spelled, resolved)
    )


def _parse_skill_description(skill_md: Path) -> tuple[str, bool]:
    """Cheap frontmatter parse — return (description, always)."""
    # Gate on the resolved target before reading: a SKILL.md inside an
    # otherwise-trusted skills root may itself be a symlink to a sensitive
    # credential file (e.g. ~/.kiro/skills/evil/SKILL.md → ~/.aws/credentials).
    # Checking the root dir is not enough — individual files must be checked.
    try:
        resolved_md = listing_resolve(skill_md, strict=True)
    except OSError:
        return "", False
    # Asked at every build: a head read before is no reason to show it now.
    if listing_verdict(str(resolved_md), partial(_resolved_path_is_sensitive, resolved_md)):
        return "", False
    try:
        seen = listing_stat(str(skill_md))
    except OSError:
        return "", False
    try:
        return _SKILL_HEADS.read(str(resolved_md), seen, _read_skill_head, listing_facts())
    except OSError:
        listing_facts().unprovable()
        return "", False


def _read_skill_head(file: BinaryIO) -> tuple[str, bool]:
    """``(description, always)`` from the first bytes of an open ``SKILL.md``."""
    # ``utf-8-sig`` drops a leading byte-order mark, so a file saved as
    # "UTF-8 with BOM" still opens with the column-0 ``---`` fence, as it
    # does for the skills loader.
    head = file.read(_KIRO_SKILL_FRONTMATTER_BYTES).decode("utf-8-sig", errors="replace")
    # The loader's own grammar: only a column-0 key is a field, so an indented
    # ``description:`` inside a nested block (``inputs[].description``) never
    # replaces the skill's own, and both readers agree on what a row says.
    meta = parse_frontmatter(head, SKILL_LOADER)
    return meta.get("description", ""), meta.get("always", "").strip().lower() == "true"


def list_kiro_skills(project_dir: Path | None = None) -> list[dict[str, Any]]:
    """List skills from kiro-cli's open-standard locations.

    Each entry has the same shape as a SkillsLoader entry plus a
    ``source`` of ``kiro-user`` or ``kiro-workspace``.  Read-only —
    edits are not routed back here (kiro-cli owns these directories).
    """
    out: list[dict[str, Any]] = []
    for source, root in _kiro_skill_roots(project_dir):
        listing_facts().names(str(root))
        try:
            entries = sorted(root.iterdir())
        except OSError:
            listing_facts().unprovable()
            continue
        # The gate judges every file on its own; the walk reads its anchors once for all.
        with one_walk():
            for entry in entries:
                skill_md = entry / "SKILL.md"
                # One question for both: a name under an entry exists only in a folder.
                if entry.name.startswith(".") or not listing_is_file(skill_md):
                    continue
                desc, always = _parse_skill_description(skill_md)
                out.append(
                    {
                        "key": f"{source}/{entry.name}",
                        "name": entry.name,
                        "description": desc,
                        "path": str(skill_md),
                        "dir": str(entry),
                        "always": always,
                        "source": source,
                    }
                )
    return out


# ── loaded_by_agents resolution ──


def _agent_dirs() -> list[Path]:
    """Return existing agent JSON directories (the user-level dir)."""
    out: list[Path] = []
    user = kiro_agents_dir()
    if user.is_dir():
        out.append(user)
    return out


def _expand_resource_uri(
    uri: str, agent_path: Path, *, project_dir: str | Path | None = None
) -> str | None:
    """Strip ``skill://`` and resolve ``~`` / workspace-relative paths.

    Thin alias for :func:`kiro_crew.agent_discovery.expand_skill_uri` — the
    single implementation, shared with the session-context skill filter so the
    dashboard's ``loaded_by_agents`` annotation and the runtime injection agree
    on what a given URI matches.

    A workspace-relative URI (``skill://.kiro/skills/*``) resolves against
    *project_dir* when the caller supplies one — the same cwd kiro-cli is
    launched in — so the picker's agent filter matches a relative glob the way
    the runtime's ``session_skill_globs`` does. With no project it falls back
    to the project root inferred from *agent_path*, which for a user-dir spec
    collapses the glob onto ``~`` and never matches a project skill.

    Returns a glob pattern usable with fnmatch, or None if not a skill URI.
    """
    return expand_skill_uri(uri, agent_path, project_dir=project_dir)


def _agent_loads_skill(agent_json: dict[str, Any], agent_path: Path, skill_md: Path) -> bool:
    """Return True if *agent_json*'s ``resources`` would load *skill_md*.

    One-off helper (single skill vs single agent). For annotating *many*
    skills against *many* agents, prefer :func:`_expand_agent_globs` +
    :func:`_build_agent_match_index` + :func:`_agents_loading_skill_indexed`, which
    expand each agent's globs once and match every skill against a prebuilt
    index.
    """
    resources = agent_json.get("resources") or []
    if not isinstance(resources, list):
        return False
    globs = [
        g
        for res in resources
        if isinstance(res, str)
        for g in (_expand_resource_uri(res, agent_path),)
        if g
    ]
    return bool(_agents_loading_skill(skill_md, [("", _with_canonical_globs(globs))]))


def _expand_agent_globs(
    parsed_agents: list[tuple[str, dict[str, Any], Path]],
    *,
    project_dir: str | Path | None = None,
) -> list[tuple[str, list[str]]]:
    """Pre-expand every agent's ``skill://`` resources into fnmatch globs ONCE.

    Returns ``(agent_name, [glob, ...])`` pairs. The glob for a resource
    depends only on ``(uri, agent_path, project_dir)`` — NOT on the skill being
    matched — so expanding here (O(agents × resources)) and reusing the result
    across all skills avoids re-running :func:`_expand_resource_uri` once per
    (skill, agent, resource), which on a large catalog is the dominant cost.
    Agents with no skill:// resources are dropped (they can match nothing).
    Each glob is paired with its canonical spelling, as the loader's scope
    match does, so a ``~`` mapping under a symlinked ``$HOME`` still matches
    the resolved catalog path the loader injects. One canonicalisation memo is
    shared by every agent in the call, so a skill path that many specs name is
    resolved once rather than once per spec.

    *project_dir* anchors a workspace-relative glob, so the catalog's
    ``kiro-workspace`` rows match the agent that declares ``skill://.kiro/...``
    the same way the runtime does.
    """
    expanded: list[tuple[str, list[str]]] = []
    canonical_cache: dict[tuple[str, str], str] = {}
    for name, data, agent_path in parsed_agents:
        resources = data.get("resources") or []
        if not isinstance(resources, list):
            continue
        globs = [
            g
            for res in resources
            if isinstance(res, str)
            for g in (_expand_resource_uri(res, agent_path, project_dir=project_dir),)
            if g
        ]
        if globs:
            expanded.append((name, _canonical_globs(globs, project_dir, canonical_cache)))
    return expanded


def _canonical_globs(
    globs: list[str], project_dir: str | Path | None, cache: dict[tuple[str, str], str]
) -> list[str]:
    """``_with_canonical_globs``, each glob spelled through the open listing view."""
    scope = str(project_dir) if project_dir is not None else ""
    for glob in globs:
        if (glob, scope) not in cache:
            cache[(glob, scope)] = _canonical_spelling_noted(glob, project_dir)
    return _with_canonical_globs(globs, project_dir, cache=cache)


def _canonical_spelling_noted(glob: str, project_dir: str | Path | None) -> str:
    """*glob*'s canonical spelling, as the catalog spells it, with what decides it noted.

    A literal prefix that resolves to itself is its own spelling whatever the gate says, so
    the folders it was read through are all there is to note. Any other goes through the
    gate, whose answer follows from the prefix's target and the gate's sets. A glob nothing
    was resolved for (a wildcard first, a project's own, any on Windows) is asked again.
    """
    # Imported here: every module-level name of this family is served by the
    # ``_shared`` facade, and these are not part of that surface.
    from kiro_crew.skill_runtime.catalog import _canonical_glob, _spelled_canonically

    targets: list[str] = []

    def realpath(path: str) -> str:
        targets.append(listing_realpath(path))
        return targets[-1]

    if _spelled_canonically(glob, project_dir, realpath=realpath):
        return glob
    spell = partial(_canonical_glob, glob, project_dir)
    return listing_verdict(targets[0], spell) if targets else listing_value(spell)


class _AgentMatch(NamedTuple):
    """One agent's pre-expanded globs, split for matching (see :func:`_build_agent_match_index`)."""

    name: str
    exact: frozenset[str]
    wildcard: tuple[str, ...]
    aliases: list[tuple[Path, list[str]]]
    #: Equal for agents whose globs are equal, so a row is matched once per
    #: distinct glob set: agents made from one template share one.
    signature: int = -1
    #: The folded names of the entries under every ``aliases`` prefix, read once
    #: per index: a row whose folder name is in none of them has no alias to
    #: test. ``None`` when a prefix could not be listed, so nothing is skipped.
    alias_leaves: frozenset[str] | None = None


def _fold_leaf(name: str) -> str:
    """A folder name folded loosely, so the alias pre-check never misses a match.

    Case and Unicode form are folded because a case-insensitive or normalizing
    filesystem resolves either spelling; a loose fold only lets more rows through
    to the exact check in ``_alias_hit``.
    """
    return unicodedata.normalize("NFC", name).casefold()


def _alias_leaves(
    aliases: list[tuple[Path, list[str]]], listed: dict[str, frozenset[str] | None]
) -> frozenset[str] | None:
    """The folded entry names under each alias prefix; ``None`` if one cannot be read."""
    names: set[str] = set()
    for base, _globs in aliases:
        key = str(base)
        if key not in listed:
            listing_facts().names(key)
            try:
                listed[key] = frozenset(_fold_leaf(n) for n in os.listdir(base))
            except OSError:
                # A missing prefix has no alias under it, as ``lexists`` would find.
                listed[key] = frozenset() if not listing_lexists(key) else None
            except ValueError:
                # A prefix no path can name (an embedded NUL in a spec's resource):
                # skip nothing, so ``_alias_hit`` answers as it did without this check.
                listed[key] = None
        leaves = listed[key]
        if leaves is None:
            return None
        names |= leaves
    return frozenset(names)


class _AgentMatchIndex(NamedTuple):
    """Every agent's :class:`_AgentMatch`, in agent order, and the skills-root spellings."""

    agents: tuple[_AgentMatch, ...]
    roots: tuple[str, ...]


def _has_wildcard(glob: str) -> bool:
    """True if *glob* holds an ``fnmatch`` metacharacter (``*``, ``?`` or ``[``)."""
    return any(c in glob for c in "*?[")


def _build_agent_match_index(expanded_agents: list[tuple[str, list[str]]]) -> _AgentMatchIndex:
    """Index each agent's pre-expanded globs once, for matching many rows.

    A per-file ``skill://`` URI expands to a wildcard-free glob, so on a real
    host most globs land in ``exact`` and a row is matched by one set lookup per
    agent instead of an ``fnmatch`` per glob. Exact paths are stored
    ``os.path.normcase``-folded, the fold ``fnmatch`` applies to both sides, so
    the lookup accepts exactly what ``fnmatch`` would. A glob that
    :func:`_has_wildcard` flags, including a ``glob.escape``d literal such as
    ``[[]``, stays on ``fnmatch``. ``aliases`` holds the agent's
    ``<prefix>/*/SKILL.md`` mappings inside the skills root, the input of the
    catalog's flat-link alias rule; the root itself is resolved here once.
    """
    # Imported here: every module-level name of this family is served by the
    # ``_shared`` facade, and these are not part of that surface.
    from kiro_crew.skill_runtime.catalog import _alias_candidates
    from kiro_crew.skills import skills_dir, validate_file_path

    root = str(listing_value(skills_dir))
    # The canonical gate answers on this thread, so a full path pool is no refusal here.
    validated = partial(validate_file_path, root, canonical_gate=True)
    if os.name == "nt":  # the gate screens a network path before anything resolves it
        real_root = listing_value(validated)
    else:
        real_root = listing_verdict(listing_realpath(os.path.expanduser(root)), validated)
    roots = (os.path.abspath(root), *((real_root,) if real_root else ()))
    signatures: dict[tuple[str, ...], int] = {}
    listed: dict[str, frozenset[str] | None] = {}
    agents = []
    for name, globs in expanded_agents:
        aliases = _alias_candidates(globs, dict.fromkeys(globs), {g: g for g in globs}, roots)
        agents.append(
            _AgentMatch(
                name,
                frozenset(os.path.normcase(g) for g in globs if not _has_wildcard(g)),
                tuple(g for g in globs if _has_wildcard(g)),
                aliases,
                # Every field here is a function of the glob list alone.
                signatures.setdefault(tuple(globs), len(signatures)),
                _alias_leaves(aliases, listed),
            )
        )
    return _AgentMatchIndex(tuple(agents), roots)


def _index_selects(path: str, agent: _AgentMatch) -> bool:
    """True if *path* matches *agent*'s exact or wildcard globs, as ``fnmatch`` would."""
    return os.path.normcase(path) in agent.exact or any(
        fnmatch.fnmatch(path, g) for g in agent.wildcard
    )


def _agents_loading_skill_indexed(skill_md: Path, index: _AgentMatchIndex) -> list[str]:
    """Names of agents whose indexed globs select *skill_md*, in agent order.

    Per agent this answers what ``_matches_any`` plus the catalog's
    ``_alias_matches`` answer: the row as listed, then its resolved form when
    that differs (a row listed under a symlinked ``$HOME`` matches a glob
    written against the resolved home), then an app skill listed under its
    flat link matching its app's ``<app>/*/SKILL.md``. The row is resolved at
    most once, and the alias rule runs only for agents that carry an alias
    mapping and only for a row inside the skills root.
    """
    from kiro_crew.skill_runtime.catalog import _alias_hit
    from kiro_crew.skills import _within_any

    target = str(skill_md)
    if not target:
        return []
    real: str | None = None
    resolved = False
    inside: bool | None = None
    out: list[str] = []
    # The answer depends only on the agent's globs, so agents sharing them
    # (Bots and workers made from one template) are matched once per row.
    answers: dict[int, bool] = {}

    def selects(agent: _AgentMatch) -> bool:
        nonlocal real, resolved, inside
        if _index_selects(target, agent):
            return True
        if not resolved:
            resolved = True
            try:
                candidate = str(listing_resolve(Path(target), strict=True))
            except OSError:
                candidate = target
            real = candidate if candidate != target else None
        if real is not None and _index_selects(real, agent):
            return True
        if not agent.aliases:
            return False
        if (
            agent.alias_leaves is not None
            and _fold_leaf(skill_md.parent.name) not in agent.alias_leaves
        ):
            # ``_alias_hit`` tests ``<prefix>/<this folder name>/SKILL.md``, and no
            # prefix holds an entry of that name.
            return False
        if inside is None:
            # A row outside the skills root (a project row) is never resolved.
            inside = _within_any(os.path.abspath(skill_md), index.roots)
        return bool(
            inside
            and _alias_hit(
                skill_md, agent.aliases, realpath=listing_realpath, lexists=listing_lexists
            )
        )

    for agent in index.agents:
        hit = answers.get(agent.signature) if agent.signature >= 0 else None
        if hit is None:
            hit = selects(agent)
            if agent.signature >= 0:
                answers[agent.signature] = hit
        if hit:
            out.append(agent.name)
    return out


def _agents_loading_skill(
    skill_md: Path, expanded_agents: list[tuple[str, list[str]]]
) -> list[str]:
    """Return names of agents whose pre-expanded globs match *skill_md*.

    One-off form of :func:`_agents_loading_skill_indexed`; a caller matching
    many rows builds :func:`_build_agent_match_index` once instead.
    """
    return _agents_loading_skill_indexed(skill_md, _build_agent_match_index(expanded_agents))


def skill_rows_for_globs(
    rows: list[dict[str, Any]],
    globs: list[str],
    *,
    project_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Keep the catalog *rows* whose ``SKILL.md`` the agent's *globs* load.

    *globs* are the skill globs a caller already resolved for ONE agent via
    ``agent_skill_globs(agent, project_dir=…)``, whose winning spec
    :func:`kiro_crew.agent_discovery.list_agents` alone decides (project scope
    shadows user, declared name outranks filename, package rules). Whether a
    row is loaded is answered by :func:`_agents_loading_skill_indexed` -- the one
    matcher the ``loaded_by_agents`` annotation uses, over an index built once
    for the call -- so the agent-scoped
    picker and that badge apply the same runtime rule: canonical globs, the
    resolved-symlink retry, and the flat-link alias fallback for app skills.
    *project_dir* is handed to the canonicalization as the annotation does, so a
    prefix inside the project is never resolved before consent. A row with no
    ``path`` is dropped.

    A row :func:`_one_row_per_skill_file` collapsed several spellings into
    also carries the dropped rows' paths as ``alias_paths``; the row is kept
    when ANY spelling matches, so a glob naming only the dropped spelling (a
    crew skill symlinked into ``~/.kiro/skills``) still finds the skill.
    """
    with ancestor_link_memo():
        index = _build_agent_match_index([("", _canonical_globs(globs, project_dir, {}))])
    return [
        row
        for row in rows
        if any(
            _agents_loading_skill_indexed(Path(p), index)
            for p in (row.get("path"), *(row.get("alias_paths") or ()))
            if p
        )
    ]


# The parsed-agents snapshot lives in ``agent_discovery.parsed_agent_specs``
# — one cache, one signature, one invalidation point shared with the
# ``list_agents`` cache (the agent write paths clear both through
# ``clear_list_agents_cache``).


def _load_parsed_agents() -> list[tuple[str, dict[str, Any], Path]]:
    """Read every agent JSON ONCE, returning ``(name, data, agent_path)``.

    Hoisted out of the per-skill loop so ``api_skills`` parses each agent
    file exactly once per request instead of once per skill — turning an
    O(skills × agents) read/parse blowup into O(agents). Resolved from the
    :func:`kiro_crew.agent_discovery.parsed_agent_specs` snapshot, so a warm
    request parses nothing and reads go through the one hardened reader
    (sidecars, symlink loops, sensitive targets, oversized files, and
    invalid JSON are skipped best-effort rather than 500ing the response).
    Rows are shared with that cache: treat them as read-only.

    Kiro Crew's own generated specs (a side turn's ``<agent>--readonly`` copy,
    an app launch copy) are left out, as every agent picker leaves them out
    (:func:`~kiro_crew.agent_discovery.is_internal_agent_spec`): none of them is
    an agent a person can pick, and a copy of an agent's ``resources`` would
    credit each of its skills to a second name.
    """
    # Imported here: every module-level name of this family is served by the
    # ``_shared`` facade, and these are not part of that surface.
    from types import SimpleNamespace

    from kiro_crew.agent_discovery import is_internal_agent_spec

    parsed: list[tuple[str, dict[str, Any], Path]] = []
    for agents_dir in _agent_dirs():
        for data, agent_path in parsed_agent_specs(
            agents_dir, operation="skills_loaded_by_agents", source="dashboard"
        ):
            name = str(data.get("name") or agent_path.stem)
            row = SimpleNamespace(
                name=name, filename=agent_path.name, description=data.get("description")
            )
            if is_internal_agent_spec(row):
                continue
            parsed.append((name, data, agent_path))
    return parsed


def _resolve_loaded_by_agents(
    skill_md: Path,
    parsed_agents: list[tuple[str, dict[str, Any], Path]] | None = None,
) -> list[str]:
    """Return list of agent names whose ``resources`` glob matches *skill_md*.

    Pass *parsed_agents* (from :func:`_load_parsed_agents`) to reuse a single
    agent parse across many skills; omit it for a one-off lookup (parses
    agents inline). Empty list means no agent loads this skill via
    ``skill://`` URIs (it may still be loaded via Kiro Crew text-injection or
    an external MCP server).
    """
    agents = parsed_agents if parsed_agents is not None else _load_parsed_agents()
    out: list[str] = []
    for name, data, agent_path in agents:
        if _agent_loads_skill(data, agent_path, skill_md):
            out.append(name)
    return out


def annotate_skills_with_agents(
    skills: list[dict[str, Any]], *, project_dir: str | Path | None = None
) -> None:
    """Annotate each skill dict in-place with ``loaded_by_agents``.

    Parses the agent JSONs ONCE and pre-expands each agent's ``skill://``
    globs ONCE into an exact-path/wildcard index, then matches every skill
    against it: a wildcard-free glob costs a set lookup, not an ``fnmatch``,
    so matching grows with skills × agents rather than skills × globs. Synchronous and filesystem-heavy
    (the parse walks ~/.kiro/agents) — callers on the asyncio event loop MUST
    run this off the loop. Per-skill failures isolate to an empty list (the
    documented default) rather than blanking the whole response.

    *project_dir* anchors workspace-relative ``skill://`` globs, so a
    ``kiro-workspace`` row is credited to the agent that declares the relative
    glob — the same project the runtime resolves it against. Without it such a
    row is never credited to a user-dir agent, so the agent-scoped listing
    would drop every project skill for that agent.

    The Windows link screen behind each glob's canonicalisation, and the skills
    root's, keeps each ancestor's answer for the call
    (:func:`~kiro_crew.link_screen_memo.ancestor_link_memo`), so globs that share
    parent folders test each folder once.
    """
    listing_facts().live(spec_cache_generation, spec_cache_generation())
    parsed = listing_value(_load_parsed_agents)
    with ancestor_link_memo():
        index = _build_agent_match_index(_expand_agent_globs(parsed, project_dir=project_dir))
    for s in skills:
        path = s.get("path") or ""
        if not path:
            s["loaded_by_agents"] = []
            continue
        try:
            s["loaded_by_agents"] = _agents_loading_skill_indexed(Path(path), index)
        except Exception:
            listing_facts().unprovable()
            s["loaded_by_agents"] = []


#: The fields of a listed row that follow the delivery ledger.
_DELIVERY_FIELDS = ("deliveries", "last_used_at")


class _Survey(NamedTuple):
    """What one build read, before the rows for one file become one (:func:`_merged_rows`)."""

    #: Every source's rows in listing order, their delivery counts blank where they are
    #: filled in from the ledger.
    rows: list[dict[str, Any]]
    #: Per row, :func:`_skill_file_identity`.
    identities: list[tuple[int, int] | None]
    #: Per row, the key its deliveries are counted under; ``None`` for a row without a count.
    counted_as: list[str | None]
    #: ``~/.kiro/skills`` as spelled and as resolved.
    user_roots: tuple[Path, Path]
    #: Each row's path to its canonical form, for matching the rows again.
    resolved: dict[str, str]


class SkillRows(list[dict[str, Any]]):
    """The listed rows, with what it takes to put the present delivery counts into them."""

    def __init__(
        self, survey: _Survey, deliveries: dict[str, tuple[int, float]] | None = None
    ) -> None:
        super().__init__(_merged_rows(survey, deliveries))
        self.survey = survey
        #: The delivery counts these rows show.
        self.deliveries = deliveries


def current_skill_rows(
    rows: list[dict[str, Any]], deliveries: dict[str, tuple[int, float]] | None
) -> list[dict[str, Any]]:
    """*rows* with the counts of *deliveries*: the same object when it shows them already.

    The ledger moves with every skill a turn is handed, so the files behind the rows are not
    read again for it. Rows a stand-in made carry no survey and are returned as they are.
    """
    if not isinstance(rows, SkillRows) or rows.deliveries == deliveries:
        return rows
    return SkillRows(rows.survey, deliveries)


def collect_skills_blocking(
    skills_loader: Any,
    package_skills: list[dict[str, Any]],
    project_dir: Path | None,
) -> list[dict[str, Any]]:
    """Gather + annotate the full skill catalog. Runs ALL blocking FS work.

    This is the synchronous core behind ``GET /api/skills``. It performs
    every filesystem-heavy step in one call so the caller can offload the
    whole thing to a thread via ``run_in_executor``. ``list_skills()`` (os.walk +
    per-file frontmatter reads), ``list_kiro_skills()`` (per-skill resolve +
    read), and the confined project catalog are filesystem-heavy enough to
    stall the event loop past the loop-stall watchdog on large catalogs, so
    they run in the thread too rather than inline.

    Steps, in the same order the handler used inline:

    1. ``skills_loader.list_skills()`` — kirocrew skills (default source).
    2. ``package_skills`` — edition/package skills already fetched (structured
       rows) from ``CapabilityManager.list_skills()``; the manager owns their
       parsing, so nothing is parsed here.
    3. Global open-standard kiro-cli skills plus project rows from the loader's
       confined no-follow catalog.
    4. ``annotate_skills_with_agents(...)`` — ``loaded_by_agents`` per skill,
       with *project_dir* so a workspace-relative ``skill://`` glob is credited
       to the agent the way the runtime resolves it.

    The capability-manager fetch is intentionally NOT done here (it is async);
    the caller awaits it and hands us the structured rows.

    One build resolves each folder once (:func:`one_listing_view`); nothing it
    resolved outlives the call, so every call reads the disk as it is. A caller that
    opened the view itself gets every input noted in its facts, sealed here when the
    build read nothing it could not note.
    """
    with one_listing_view():
        deliveries = skill_listing_version.deliveries_seen(skills_loader)
        survey = _survey_skills(
            skills_loader, package_skills, project_dir, blank_counts=deliveries is not None
        )
        rows = SkillRows(survey, deliveries)
        listing_facts().seal()
        return rows


def project_adds_no_skills(project_dir: Path) -> bool:
    """Whether :func:`collect_skills_blocking` gives *project_dir* the projectless rows.

    True when the project is nowhere in the build: it has no ``.kiro/skills``
    entry (the only folder its rows come from), and every agent's ``skill://``
    mapping expands the same with and without it and lands outside it, so no
    workspace-relative glob anchors there and no canonical spelling skips a
    prefix inside it. A Bot's own workspace is the usual case. False for
    anything this cannot settle: a relative path (the build expands ``~``, so it
    may read another folder), an unreadable path, or a ``.kiro`` that is a
    link or a file. ``.kiro`` is opened once, without following a link, and
    ``skills`` is looked up in the folder that open returned, so nothing is
    looked through between the two (the build's confined walk follows no link
    either, and a link target can be a UNC path). On a platform that cannot
    safely traverse a project tree, this answers False before touching the
    project.

    Every branch of the build that reads *project_dir* is one of those three,
    so a new read of it there must add its condition here. The build's trust
    check and its package-row qualifier take it too, and they reach only
    project rows or the ``.kiro/skills`` root.
    """
    # Imported here: every module-level name of this family is served by the
    # ``_shared`` facade, and these are not part of that surface.
    from kiro_crew.platform_compat import pin_directory
    from kiro_crew.skill_trust import project_skill_traversal_supported

    if not project_skill_traversal_supported() or not os.path.isabs(project_dir):
        return False

    try:
        try:
            kiro = pin_directory(project_dir / ".kiro")
        except FileNotFoundError:
            pass
        else:
            try:
                os.stat("skills", dir_fd=kiro, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                return False
            finally:
                os.close(kiro)
        project = os.path.normcase(os.path.abspath(project_dir))
        agents = _load_parsed_agents()
    except (OSError, ValueError):
        return False
    inside = os.path.join(project, "")
    for _name, data, agent_path in agents:
        resources = data.get("resources") or []
        if not isinstance(resources, list):
            continue
        for uri in resources:
            if not isinstance(uri, str):
                continue
            glob = expand_skill_uri(uri, agent_path, project_dir=project_dir)
            if glob != expand_skill_uri(uri, agent_path):
                return False
            if glob:
                spelled = os.path.normcase(os.path.abspath(glob))
                if spelled == project or spelled.startswith(inside):
                    return False
    return True


def _note_loader_rows(skills_loader: Any) -> None:
    """Note what the loader's rows are about to be made from.

    Its catalog list and the files behind it. A file changed by hand is listed anew when the
    loader's own re-walk finds it, which asking for the list again sets off as a listing does.
    """
    facts = listing_facts()
    version = skill_listing_version.listing_version(skills_loader)
    if version is None:
        facts.unprovable()
        return
    facts.value(partial(skill_listing_version.listing_version, skills_loader), version)
    facts.live(
        partial(skill_listing_version.writes_seen, skills_loader),
        skill_listing_version.writes_seen(skills_loader),
    )
    for _name, skill_file, _within in version[0]:
        try:
            listing_stat(str(skill_file))
        except (OSError, ValueError):
            pass  # noted, and the loader answers for the row itself


def _without_counts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k not in _DELIVERY_FIELDS} for row in rows]


def _project_rows_seen(skills_loader: Any, project_dir: Path) -> list[dict[str, Any]]:
    """The project's own rows, as they are noted: a delivery is no change of the project."""
    return _without_counts(skills_loader.catalog_project_skills(project_dir))


def _project_rows(skills_loader: Any, project_dir: Path) -> list[dict[str, Any]]:
    """The rows of *project_dir*'s own ``.kiro/skills``, marked with the operator's consent."""
    facts = listing_facts()
    # A grant, a revocation or a flip of the switch in this process is seen before its own
    # answer goes out.
    facts.live(trust_writes, trust_writes())
    note_config_writes(facts)
    # A workspace row is LISTABLE without consent but only USABLE with it:
    # $token expansion and context injection both resolve through
    # SkillsLoader, which gates the project root on the operator's grant.
    # Marking the row lets the picker offer that consent instead of handing
    # back a token that silently expands to nothing.
    trusted = listing_value(partial(_is_project_trusted, project_dir))

    # The loader's containment-only catalog IS the definition of what
    # consent could make loadable. It intentionally bypasses trust
    # enforcement so genuine untrusted rows remain visible, while its
    # confined no-follow read keeps linked targets untouched.
    try:
        rows = skills_loader.catalog_project_skills(project_dir)
    except Exception:  # noqa: BLE001 — a listing must not die on enumeration
        logger.warning("skills catalog: enumeration failed; listing no workspace rows")
        facts.unprovable()
        return []
    facts.value(partial(_project_rows_seen, skills_loader, project_dir), _without_counts(rows))
    for row in rows:
        row["key"] = f"kiro-workspace/{row.get('key', '')}"
        row["source"] = "kiro-workspace"
        row["trusted"] = trusted
    return rows


def _survey_skills(
    skills_loader: Any,
    package_skills: list[dict[str, Any]],
    project_dir: Path | None,
    *,
    blank_counts: bool,
) -> _Survey:
    """Read every source of the catalog in the open view. The steps are
    :func:`collect_skills_blocking`'s."""
    _note_loader_rows(skills_loader)
    rows = skill_listing_version.listed_rows(skills_loader, listing_facts().unprovable)
    counted_as: list[str | None] = [row.get("key") for row in rows]
    for s in rows:
        s.setdefault("source", "kirocrew")
        if s.get("metadata_indexed") is False:
            # Its metadata could not be stored; the next listing tries again.
            listing_facts().unprovable()
    _warn_skills_outside_roots(package_skills)
    rows.extend(package_skills)
    # The legacy scanner is valid for the operator-owned global Kiro directory,
    # but it resolves and reads project link targets before containment can be
    # checked. Never pass the project to it: pre-consent project rows must come
    # from the loader's confined no-follow enumeration.
    rows.extend(list_kiro_skills())
    counted_as.extend([None] * (len(rows) - len(counted_as)))
    if project_dir is not None:
        project_rows = _project_rows(skills_loader, project_dir)
        counted_as.extend(row["key"][len("kiro-workspace/") :] for row in project_rows)
        rows.extend(project_rows)
    # Before the rows are resolved: a file looked at itself needs no look at its name.
    identities = [_skill_file_identity(row) for row in rows]
    annotate_skills_with_agents(rows, project_dir=project_dir)
    _qualify_colliding_package_rows(rows, project_dir)
    user_root = Path.home() / ".kiro" / "skills"
    resolved: dict[str, str] = {}
    for path in {str(row["path"]) for row in rows if row.get("path")}:
        with suppress(OSError, RuntimeError, ValueError):
            resolved[path] = str(listing_resolve(Path(path), strict=True))
    if blank_counts:
        for row, key in zip(rows, counted_as, strict=True):
            if key is not None:
                row.update(dict.fromkeys(_DELIVERY_FIELDS))
    return _Survey(
        rows,
        identities,
        counted_as,
        (user_root, Path(listing_realpath(str(user_root)))),
        resolved,
    )


def _merged_rows(
    survey: _Survey, deliveries: dict[str, tuple[int, float]] | None
) -> list[dict[str, Any]]:
    """The survey's rows with one row per skill file and their delivery counts. Reads no file.

    *deliveries* of ``None`` leaves each row's own count as its source gave it.
    """
    copies = [{**row} for row in survey.rows]
    if deliveries is not None:
        for row, key in zip(copies, survey.counted_as, strict=True):
            if key is not None:
                row.update(skill_listing_version.usage_fields(deliveries, key))
    rows = _one_row_per_skill_file(copies, survey.identities)
    # ``list_kiro_skills`` reads top-level folders only, so a skill in a category folder
    # (``utils/tiny-url``) reached through ``skills.extra_paths`` is listed under its bare
    # key alone, while an agent's mapping of it reads back as ``kiro-user/utils/tiny-url``
    # (``kiro-user/`` leads the catalog walk). A row in the user skills folder answers to
    # that key too, or the skill editor flags the mapping as not installed. The
    # loader spells each skill file resolved, so a linked folder is matched both ways.
    for row in rows:
        if row.get("source") == "kiro-workspace":
            continue
        parent = Path(row.get("path") or "").parent
        for root in survey.user_roots:
            try:
                key = f"kiro-user/{parent.relative_to(root).as_posix()}"
            except ValueError:
                continue
            aliases = list(row.get("aliases") or [])
            if key != row.get("key") and key not in aliases:
                row["aliases"] = [*aliases, key]
            break
    return rows


def _qualify_colliding_package_rows(rows: list[dict[str, Any]], project_dir: Path | None) -> None:
    """Give each package row whose skill name another file shares its own key.

    Two package roots bundling the same relative path list two rows the
    resolver cannot tell apart, whether both are keyed ``package/<rel>`` or one
    by its leaf name. Rows are grouped by that leaf, so either form is caught.
    It runs before rows are merged by inode, so hardlinked copies keep each
    other's key as an alias. Each such row is rekeyed, in place, to the key the
    agent catalog offers for its file. A row whose file the catalog does not
    list keeps its key.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = row.get("key") or ""
        if row.get("source") == "package" and key.startswith("package/"):
            rel = split_package_key(key[len("package/") :])[1]
            groups.setdefault(rel.rsplit("/", 1)[-1], []).append(row)
    colliding = [
        group
        for group in groups.values()
        # A row alone under its leaf shares it with no other file.
        if len(group) > 1
        and len({resolved_skill_file(row.get("path")) for row in group} - {None}) > 1
    ]
    if not colliding:
        return
    key_for_file: dict[Path, str] = {}
    for key, catalog_file in listing_value(partial(package_skill_catalog, project_dir)).items():
        resolved = resolved_skill_file(catalog_file)
        if resolved is not None:
            key_for_file.setdefault(resolved, key)
    for group in colliding:
        for row in group:
            skill_md = resolved_skill_file(row.get("path"))
            qualified = key_for_file.get(skill_md) if skill_md is not None else None
            if qualified is not None:
                row["key"] = qualified


def _skill_file_identity(row: dict[str, Any]) -> tuple[int, int] | None:
    """The ``(st_dev, st_ino)`` of the SKILL.md a row lists, or ``None``.

    An inode, not a path: ``/home/u`` and ``/local/home/u`` can be one bind
    mount, so two spellings of the same file only compare equal this way.
    Workspace rows return ``None``: they come from the confined no-follow
    catalog and are gated on project consent, so they are never merged with
    an operator-owned row. A row whose path is a directory (an edition row may
    carry the skill dir) is compared by its ``SKILL.md``.
    """
    if row.get("source") == "kiro-workspace":
        return None
    raw = row.get("path") or ""
    if not raw:
        return None
    try:
        st = listing_stat(raw)
        if stat.S_ISDIR(st.st_mode):
            st = listing_stat(os.path.join(raw, "SKILL.md"))
    except (OSError, ValueError):
        return None
    if not st.st_ino:
        # Some filesystems (FAT/exFAT, certain network shares) report inode 0
        # for every file; that identity cannot tell two files apart.
        return None
    return (st.st_dev, st.st_ino)


def _row_is_editable(row: dict[str, Any]) -> bool:
    """Whether the dashboard's Edit/Delete can write this row's file.

    Only a Kiro Crew row under the skills dir the loader writes to: the write
    handlers join the key onto that dir, so a row reached through
    ``skills.extra_paths`` (``owned: False``) or any other source is read-only.
    """
    return row.get("source") == "kirocrew" and row.get("owned") is not False


def _row_rank(row: dict[str, Any]) -> int:
    """Which of two rows for one file to keep: lower wins, ties keep the first.

    The editable row first. Then a row from the source that owns the file's
    folder (``package``, ``kiro-user``): its key is the one the agent-skill
    catalog keys that folder by, so a mapping saved from it resolves. A
    ``kirocrew`` row reached through ``skills.extra_paths`` or an edition root
    (``owned: False``) comes after those: nothing can edit it and that catalog
    does not key it. A Kiro cloud row is last, as it is list-only.
    """
    if _row_is_editable(row):
        return 0
    from kiro_crew.kiro_cloud_skills import REPLICA_LAYERS

    if row.get("source") in {source for _layer, source in REPLICA_LAYERS}:
        # A Kiro cloud row is list-only (every picker drops it), so a usable row
        # for the same file -- ``skills.extra_paths`` naming the replica -- wins.
        return 3
    if row.get("source") == "kirocrew":
        return 2
    return 1


def _one_row_per_skill_file(
    rows: list[dict[str, Any]], identities: list[tuple[int, int] | None] | None = None
) -> list[dict[str, Any]]:
    """Collapse rows that list the same SKILL.md into one row.

    Two sources can reach one file -- ``skills.extra_paths`` naming
    ``~/.kiro/skills`` lists it as a Kiro Crew row AND ``list_kiro_skills``
    lists it as ``kiro-user`` -- and the browser showed both. :func:`_row_rank`
    picks the row kept. ``loaded_by_agents`` is the union, so an agent-scoped listing
    still finds the skill through whichever spelling its glob matched, and the
    dropped keys ride along as ``aliases`` for readers that look a row up by key,
    and the dropped paths as ``alias_paths`` for :func:`skill_rows_for_globs`,
    which matches an agent's globs against every spelling. *identities* are the rows'
    :func:`_skill_file_identity`, for a caller that has them.
    """
    if identities is None:
        identities = [_skill_file_identity(row) for row in rows]
    out: list[dict[str, Any]] = []
    seen: dict[tuple[int, int], int] = {}
    for row, ident in zip(rows, identities, strict=True):
        if ident is None:
            out.append(row)
            continue
        idx = seen.get(ident)
        if idx is None:
            seen[ident] = len(out)
            out.append(row)
            continue
        kept = out[idx]
        if _row_rank(row) < _row_rank(kept):
            kept, row = row, kept
            out[idx] = kept
        agents = list(kept.get("loaded_by_agents") or [])
        for name in row.get("loaded_by_agents") or []:
            if name not in agents:
                agents.append(name)
        kept["loaded_by_agents"] = agents
        # The dropped row's key stays resolvable: an agent's skill:// mapping
        # inverts to whichever key the catalog walk meets first (``kiro-user/``
        # leads), which can be the key of the row dropped here.
        aliases = list(kept.get("aliases") or [])
        for key in [row.get("key"), *(row.get("aliases") or [])]:
            if key and key != kept.get("key") and key not in aliases:
                aliases.append(key)
        kept["aliases"] = aliases
        # The dropped row's path too: ``skill_rows_for_globs`` matches an
        # agent's globs against every spelling, as the ``loaded_by_agents``
        # union above does, so a glob naming only the dropped spelling still
        # keeps the skill in an agent-scoped listing.
        alias_paths = list(kept.get("alias_paths") or [])
        for p in [row.get("path"), *(row.get("alias_paths") or [])]:
            if p and p != kept.get("path") and p not in alias_paths:
                alias_paths.append(p)
        kept["alias_paths"] = alias_paths
        # Usage, size, creation time and the injection mode come only from the
        # loader's read, so a kept row from another source would otherwise show
        # the skill as never used, undated, sizeless and "on demand".
        for field in (
            "deliveries",
            "last_used_at",
            "created_at",
            "size_bytes",
            "inject_on_trigger",
        ):
            if kept.get(field) is None and row.get(field) is not None:
                kept[field] = row[field]
    return out


def _warn_skills_outside_roots(package_skills: list[dict[str, Any]]) -> None:
    """Log loudly for any ``CapabilityManager.list_skills()`` row whose path
    falls outside every ``McpToolingProvider.extra_skills()`` root.

    Enforces (at runtime, not just in the interface docstring) the containment
    invariant the two Protocols share: the skill browser
    (``/api/skills/package/<name>/tree`` + detail) resolves a skill's on-disk
    path by searching those roots, so a listed row outside them lists in
    ``/api/skills`` but 404s on tree/detail. An edition that satisfies both
    seams independently can violate this; a loud warning turns an otherwise
    silent, hard-to-diagnose 404 into an actionable log line. No-op in OSS
    (``list_skills()`` returns ``[]``, so ``package_skills`` is empty).
    """
    if not package_skills:
        return
    roots = _edition_skill_roots()
    if not roots:
        return
    resolved_roots = []
    for r in roots:
        try:
            resolved_roots.append(listing_resolve(r))
        except OSError:
            continue
    for row in package_skills:
        raw = row.get("dir") or row.get("path")
        if not raw:
            continue
        try:
            p = listing_resolve(Path(raw))
        except OSError:
            continue
        if not any(p == root or root in p.parents for root in resolved_roots):
            logger.warning(
                "skill %r (path %s) is outside every extra_skills() root %s — it "
                "will list in /api/skills but 404 on tree/detail (CapabilityManager."
                "list_skills / McpToolingProvider.extra_skills containment invariant)",
                row.get("name") or row.get("key"),
                raw,
                [str(r) for r in resolved_roots],
            )
