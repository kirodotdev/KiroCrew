"""Where the gateway keeps the accelerator wheels it provisions, and how it imports them.

* :func:`gateway_site_dir` -- ``<data home>/gateway-site/<cache tag>``. The gateway
  unpacks hash-verified wheels here (:mod:`kiro_crew.provisioning_wheels`) and imports
  from here. ``gateway-site`` is a crew-home leaf on the ``sandbox_leaves`` READONLY list
  beside ``extras``, so a sandboxed child cannot write it and the gateway, which runs
  outside the sandbox, is its only writer. Like ``extras`` it is trusted through that
  seal and the hash check at promote time; nothing re-hashes it at read time.

* :func:`provisioning_staging_dir` -- ``<data home>/provisioning-staging``. A sandboxed
  child downloads wheels here, so the network fetch stays confined. It is never on the
  gateway's ``sys.path``, so nothing in it is imported.

The gateway's own ``site-packages`` is not sealed and provisioning does not write it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

#: The crew-home leaf of the prefix. Sealed READONLY in ``sandbox_leaves``;
#: ``test_provisioned_prefix`` pins it there.
GATEWAY_SITE_LEAF = "gateway-site"

#: Where a sandboxed child downloads wheels. Never imported.
PROVISIONING_STAGING_LEAF = "provisioning-staging"


def gateway_site_dir(home: Path | None = None) -> Path:
    """This interpreter's prefix: ``<data home>/gateway-site/<cache tag>``.

    Keyed by ``sys.implementation.cache_tag`` (``cpython-312``) because the pinned
    wheels are built per Python version: a changed minor version starts from an empty
    prefix and provisions again.
    """
    if home is None:
        from kiro_crew.config.paths import data_home

        home = data_home()
    tag = sys.implementation.cache_tag or f"py{sys.version_info[0]}{sys.version_info[1]}"
    return home / GATEWAY_SITE_LEAF / tag


def provisioning_staging_dir(dist: str = "") -> Path:
    """The wheel download area; with *dist*, the subdirectory one accelerator uses, so
    two provisioning steps never reset or promote each other's wheels."""
    from kiro_crew.config.paths import data_home

    root = data_home() / PROVISIONING_STAGING_LEAF
    return root / dist if dist else root


def _before_site_packages() -> int:
    """Index of the first ``site-packages`` or ``dist-packages`` entry, else the end."""
    for index, item in enumerate(sys.path):
        if os.path.basename(item.rstrip("/\\")) in ("site-packages", "dist-packages"):
            return index
    return len(sys.path)


def add_gateway_site_to_path(home: Path | None = None) -> None:
    """Put this interpreter's prefix on ``sys.path`` before the ``site-packages`` entries.

    Idempotent, and only when the prefix exists. A plain insert, never
    :func:`site.addsitedir`, so the prefix only adds an import location. It goes before
    ``site-packages``, which a sandboxed ``pip install`` can write, so a package of the
    same name placed there cannot shadow the verified one. The prefix holds only the
    pinned accelerator distributions, so it shadows nothing the gateway ships.
    """
    prefix = gateway_site_dir(home)
    entry = str(prefix)
    if entry not in sys.path and prefix.is_dir():
        sys.path.insert(_before_site_packages(), entry)
