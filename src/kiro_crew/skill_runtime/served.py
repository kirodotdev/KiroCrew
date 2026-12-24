"""Which user-only skill files a scope really delivers, told by the readers that deliver them."""

from __future__ import annotations

import math
import os


def readable_user_only_files(project_dirs: list[str], only: list[str] | None) -> set[str]:
    """The real path of each user-only skill file that an exact read delivers to a session
    scoped to *only*, in any of *project_dirs* (in no project when there is none).

    Each one is read, because a listed skill can still be refused: by its size, its key or
    its ``repo_scope``. Walks now, so a file just written counts. Blocking.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this package
    from kiro_crew.skill_runtime import catalog

    loader = sk.SkillsLoader(install_builtins=False)
    try:
        readable: set[str] = set()
        scopes: list[str | None] = [*project_dirs] or [None]
        for project_dir in scopes:
            scope = loader._catalog_scope_key(project_dir)
            # A stored list can lag the tree, and a first build can answer empty.
            rows = catalog._iter_uncached(loader, scope or None)
            with loader._catalog_lock:
                loader._iter_cache[scope] = (math.inf, rows)
            for row in loader.scoped_skills(project_dir=project_dir, only=only):
                if not row["user_only"]:
                    continue
                page = loader.read_scoped_skill_page(
                    row["key"], only=only, project_dir=project_dir, limit=1
                )
                if isinstance(page, sk.SkillBodyPage):
                    readable.add(os.path.realpath(row["path"]))
        return readable
    finally:
        loader.close()
