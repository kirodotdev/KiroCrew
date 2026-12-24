"""Which skill files a scope really serves, for a caller that must agree with the catalog."""

from __future__ import annotations

import math
import os


def served_files(project_dirs: list[str], only: list[str] | None) -> set[str]:
    """The real path of each skill file a session scoped to *only* can load, in no project
    and in each of *project_dirs*. Walks now, so a file just written counts. Blocking.
    """
    from kiro_crew import hooks
    from kiro_crew import skills as sk  # circular import: the facade imports this package
    from kiro_crew.skill_runtime import catalog

    loader = sk.SkillsLoader(install_builtins=False)
    try:
        served: set[str] = set()
        scopes: list[str | None] = [*project_dirs] or [None]
        for project_dir in scopes:
            key = loader._catalog_scope_key(project_dir)
            # A stored list can lag the tree, and a first build can answer empty.
            rows = catalog._iter_uncached(loader, key or None)
            with loader._catalog_lock:
                loader._iter_cache[key] = (math.inf, rows)
            for entry in catalog._scoped_entries(loader, project_dir, only):
                # A read refuses a longer file, whoever names it.
                cap = sk.PROJECT_SKILL_BODY_CAP if entry.project_root else hooks.MAX_FILE_BYTES
                path = os.path.realpath(entry.path)
                try:
                    if os.path.getsize(path) <= cap:
                        served.add(path)
                except OSError:  # removed since the walk
                    continue
        return served
    finally:
        loader.close()
