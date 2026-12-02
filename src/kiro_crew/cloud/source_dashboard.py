"""The prebuilt dashboard a cloud launch ships inside its source tarball.

Building the SPA (``npm ci`` + the vite build) is most of a cloud crew's setup
time, and the launcher's own checkout usually holds a bundle built already. This
module decides whether that bundle describes the ``website/`` being shipped and
adds it to the tarball :mod:`kiro_crew.cloud.source` writes. The bootstrap then
keeps it (``KIROCREW_PREBUILT_FRONTEND=1``) instead of rebuilding it.
"""

from __future__ import annotations

import os
import re
import tarfile
from pathlib import Path
from typing import Callable, Optional

from kiro_crew import platform_compat
from kiro_crew.pod import provision

#: Where a checkout's built dashboard sits; its build stamps are read by
#: ``stale_bundle_guard.read_dist_tree``.
DASHBOARD_DIST = Path("src", "kiro_crew", "static", "dist")
#: The path of every index.html reference into an ``assets/`` directory.
_ASSET_REF = r'(?:src|href)="([^"?#]*/assets/[^"?#]*)'


def prebuilt_dashboard(root: Path) -> Optional[Path]:
    """The checkout's built dashboard, when it was built from the ``website/`` being shipped.

    Only a root-mounted bundle inside the checkout whose stamp equals ``HEAD:website``
    on a clean ``website/`` qualifies; anything else (no stamp, a stale, dirty or
    sub-path build, git unable to answer) returns ``None`` and the instance builds
    the dashboard itself. The git probes are Dev Fleet provisioning's, which run a trusted git binary.
    """
    # Imported here, as pod.provision.has_dist does: the guard module pulls in the
    # dashboard handler stack, which a launch never otherwise loads.
    from kiro_crew.dashboard.stale_bundle_guard import read_dist_tree

    try:
        dist = (root / DASHBOARD_DIST).resolve()
        html = (dist / "index.html").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    built = read_dist_tree(dist)
    # The gateway serves the bundle at /, so each asset must be the bundle file its
    # root path names; a sub-path build's references name none.
    refs = re.findall(_ASSET_REF, html)
    if built is None or not all(r.startswith("/") and (dist / r[1:]).is_file() for r in refs):
        return None
    # static/dist is often a link to a staged copy; one leading out of the
    # checkout is not this checkout's build.
    if root.resolve() not in dist.parents:
        return None
    # A data home inside the bundle would ship with it; the tracked-file
    # exclusion of a custom KIROCREW_HOME never sees these untracked files.
    home = os.environ.get("KIROCREW_HOME")
    if home:
        home_path = Path(home).expanduser().resolve()
        if home_path == dist or dist in home_path.parents:
            return None
    if provision._resolve_oid(root, "website") != built[0] or provision._website_dirty(root):
        return None
    return dist


def _unlinked(dirpath: str, dirnames: list[str]) -> list[str]:
    """*dirnames* without the links and junctions among them (``os.walk`` follows a junction)."""
    return sorted(d for d in dirnames if not platform_compat.is_link_or_junction(Path(dirpath, d)))


def add_dashboard(
    tar: tarfile.TarFile,
    dist: Optional[Path],
    keep: Callable[[tarfile.TarInfo], Optional[tarfile.TarInfo]],
) -> None:
    """Add *dist*'s regular files to *tar* under ``src/kiro_crew/static/dist``.

    Links are skipped rather than followed: ``tar.add`` describes each name from
    ``lstat``, so a link arrives as a link member and only regular files pass.
    *keep* (the tarball's own member filter) is asked about each file's path
    inside the bundle.
    """
    if dist is None:
        return

    def _regular(ti: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
        if not ti.isreg() or keep(tarfile.TarInfo(ti.name[len(prefix) :])) is None:
            return None
        return ti

    prefix = DASHBOARD_DIST.as_posix() + "/"
    for dirpath, dirnames, filenames in os.walk(dist):
        dirnames[:] = _unlinked(dirpath, dirnames)
        for name in sorted(filenames):
            rel = Path(dirpath, name).relative_to(dist).as_posix()
            tar.add(Path(dirpath, name), arcname=prefix + rel, recursive=False, filter=_regular)
