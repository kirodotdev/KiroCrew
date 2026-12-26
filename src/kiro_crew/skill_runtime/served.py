"""Which user-only skill files a scope really delivers, told by the readers that deliver them."""

from __future__ import annotations

import io
import math
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader


def readable_user_only_files(
    project_dir: str | None,
    only: list[str] | None,
    *,
    agent: str = "",
    spec: dict[str, Any] | None = None,
) -> set[str]:
    """The real path of each user-only skill file that Crew delivers to a KAS session of
    *project_dir* scoped to *only*. *agent*'s *spec* widens the scope as the turn's own
    readers widen it: the skills it allows by name, then each companion skill.

    The turn looks *agent* up by name, and a project agent of that name wins there, while
    KAS runs *spec*. A file counts only where both scopes deliver it.
    Walks now, so a file just written counts. Blocking.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this package
    from kiro_crew.agent_discovery import with_companion_skills
    from kiro_crew.agent_sdk.named_skill_allows import with_named_skill_allows
    from kiro_crew.skill_runtime import catalog

    loader = sk.SkillsLoader(install_builtins=False)
    try:
        scope = loader._catalog_scope_key(project_dir)
        # A stored list can lag the tree, and a first build can answer empty.
        rows = catalog._iter_uncached(loader, scope or None)
        with loader._catalog_lock:
            loader._iter_cache[scope] = (math.inf, rows)
        if only is not None:
            only = with_named_skill_allows(agent, spec or {}, only, project_dir, loader)
            only = with_companion_skills(only)
        named = _scope_by_name(loader, agent, project_dir, only)
        readable = _delivered(loader, project_dir, only)
        if readable and named != only:
            readable &= _delivered(loader, project_dir, named)
        return readable
    finally:
        loader.close()


def _scope_by_name(
    loader: SkillsLoader, agent: str, project_dir: str | None, projected: list[str] | None
) -> list[str] | None:
    """The scope a turn of *agent* reads, looked up by name. *projected* where no name
    decides it: a crewmate's worker is read from its session."""
    from kiro_crew.agent_discovery import SkillScopeResolutionError, child_skill_globs
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if not agent or agent == MATE_WORKER_AGENT:
        return projected
    try:
        return child_skill_globs(
            agent, None, project_dir=project_dir, provider_type="kas", skills=loader
        )
    except SkillScopeResolutionError:
        return []  # the turn cannot read its scope either, so it loads no skill


def _delivered(loader: SkillsLoader, project_dir: str | None, only: list[str] | None) -> set[str]:
    """The user-only files a turn scoped to *only* delivers when the user names them.

    Each one is read, because a listed skill can still be refused: by its size, its key or
    its ``repo_scope``. One over the size ``$name`` loads whole does not count: only an agent
    with ``skill_search`` could page it. Nor does one with a line longer than a KAS page,
    which holds whole lines only, or one that no ``$`` token starts.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this package
    from kiro_crew import skills_body_reads
    from kiro_crew.skill_runtime import search

    # Resolved once: an exact read by key walks the scope's mappings again.
    entries = loader._scoped_entries(project_dir, only)
    # ``$`` looks a token up among the skills whose ``repo_scope`` this project meets.
    listed = [
        row
        for row in loader.list_skills(project_dir, _entries=entries)
        if not row["repo_scope"]
        or loader._repo_scope_satisfied(str(row["repo_scope"]), project_dir)
    ]
    startable = search.dollar_startable(listed)
    user_only = {row["key"] for row in listed if row["user_only"]} & startable
    readable: set[str] = set()
    with skills_body_reads.reads_are_not_loads():
        for entry in entries:
            if entry.key not in user_only:
                continue
            read = skills_body_reads._read_entry(
                loader,
                entry.key,
                entry,
                only=only,
                project_dir=project_dir,
                max_bytes=(
                    sk.PROJECT_SKILL_BODY_CAP if entry.project_root else sk.PINNED_SKILL_BODIES_CAP
                ),
            )
            line_bound = skills_body_reads.kas_read_capacity(entry.key, sk.PINNED_SKILL_BODIES_CAP)
            if read.content is not None and all(
                len(line.encode("utf-8")) <= line_bound
                # As the pager cuts them: only a line feed ends a line.
                for line in io.StringIO(read.content, newline="\n")
            ):
                readable.add(os.path.realpath(entry.path))
    return readable
