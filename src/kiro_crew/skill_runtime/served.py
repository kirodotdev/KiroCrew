"""Which user-only skill files a scope really delivers, told by the readers that deliver them."""

from __future__ import annotations

import io
import math
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.skills import _ScopedSkillEntry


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

    Each one is read, because a listed skill can still be refused: by its size, its key or
    its ``repo_scope``. Walks now, so a file just written counts. Blocking.
    """
    from kiro_crew import hooks
    from kiro_crew import skills as sk  # circular import: the facade imports this package
    from kiro_crew import skills_body_reads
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
        # Resolved once: an exact read by key walks the scope's mappings again.
        entries = loader._scoped_entries(project_dir, only)
        user_only = {
            row["key"]
            for row in loader.list_skills(project_dir, _entries=entries)
            if row["user_only"]
        }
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
                        sk.PROJECT_SKILL_BODY_CAP if entry.project_root else hooks.MAX_FILE_BYTES
                    ),
                )
                if read.content is not None and _fits_kas(read.content, entry):
                    readable.add(os.path.realpath(entry.path))
        return readable
    finally:
        loader.close()


def _fits_kas(content: str, entry: _ScopedSkillEntry) -> bool:
    """Whether *content* reaches a KAS model: whole, as ``$name`` loads *entry*'s file, or
    in the pages an exact read by its key returns."""
    from kiro_crew import skills_body_reads as reads

    try:
        if os.path.getsize(entry.path) <= reads.PINNED_SKILL_BODIES_CAP:
            return True
    except OSError:  # gone since it was read
        return False
    page = reads.kas_read_capacity(entry.key, reads.SKILL_READ_CAPACITY)
    # ``_page_skill_body`` ends a line only at a line feed, and refuses one over a page.
    lines = io.StringIO(content, newline="\n")
    return all(len(line.encode("utf-8")) <= page for line in lines)
