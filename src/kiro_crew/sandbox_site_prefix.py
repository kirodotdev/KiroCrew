"""The separate writable prefix sandboxed provisioning installs into.

The gateway's own ``site-packages`` is sealed read-only for every sandboxed
child (``sandbox_tiers._resolved_site_package_dir_targets``), so the start-up
files the interpreter reads or runs at the start of its next run stay owned by
the installer and the gateway's own updater. Sandboxed provisioning that needs
to add a distribution -- the ``memory-index`` (usearch) and FAISS installs, and a
Python app's build step -- therefore installs into THIS prefix instead, a plain
writable directory under the data home that no seal covers.

The gateway puts the prefix on its own ``sys.path`` at start, AFTER the main
``site-packages`` (so a distribution the gateway ships always wins over one
provisioned here) and with a PLAIN append rather than :func:`site.addsitedir`, so
no ``.pth`` file in the prefix is ever processed. A ``.pth`` file runs its
``import`` lines at interpreter start; appending the directory as an ordinary
path entry imports packages from it on demand and runs nothing at start, which is
the whole point of keeping provisioning out of the sealed ``site-packages``.
"""

from __future__ import annotations

import sys
from pathlib import Path

#: The data-home leaf the prefix lives in. A plain directory, not a crew-home
#: leaf with a sandbox disposition: it is deliberately left writable to sandboxed
#: children (provisioning installs here) and it holds no secret, so it needs no
#: mask and no read-only seal.
SANDBOX_SITE_LEAF = "sandbox-site"


def sandbox_install_prefix() -> Path:
    """Where sandboxed provisioning installs, under the resolved data home."""
    from kiro_crew.config.paths import data_home

    return data_home() / SANDBOX_SITE_LEAF


def ensure_sandbox_site_on_path() -> Path:
    """Create the prefix and put it on ``sys.path`` after the main site-packages.

    Called once from the start-of-process hook (:func:`config.paths.ensure_data_home`).
    Idempotent: a second call neither re-creates the directory nor adds a second
    ``sys.path`` entry. Appends plainly, so a ``.pth`` file written into the prefix
    is never processed -- only packages are imported from it, and only on demand.
    Best-effort on the ``mkdir``: a prefix that cannot be created means provisioning
    will fail its own install later with a readable error, not that start-up should
    abort.
    """
    prefix = sandbox_install_prefix()
    try:
        prefix.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Leave it off the path if it does not exist: appending a missing
        # directory would be dead weight on every import miss.
        if not prefix.is_dir():
            return prefix
    entry = str(prefix)
    if entry not in sys.path:
        # Append, never insert: the main site-packages must win, and a plain
        # append (not site.addsitedir) runs no .pth file from the prefix.
        sys.path.append(entry)
    return prefix
