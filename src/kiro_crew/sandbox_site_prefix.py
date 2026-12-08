"""The data-home directories that hold provisioned Python packages.

Two directories under the data home, with different sandbox dispositions:

* :func:`gateway_site_prefix` -- ``<data home>/gateway-site``, with one subdirectory per
  interpreter version (:func:`gateway_site_dir`). The gateway unpacks
  verified wheels here and imports from here, so it is **sealed read-only to every
  sandboxed child** (``sandbox_startup_seals._resolved_gateway_site_targets``) and the gateway
  adds it to its own ``sys.path`` with a plain append. Only the gateway writes it.

* :func:`provisioning_staging_dir` -- ``<data home>/provisioning-staging``. A
  sandboxed child downloads wheels here (the network fetch stays confined). It is
  **writable to sandboxed children** and is **never** on the gateway's ``sys.path``,
  so nothing in it is imported; the gateway verifies each wheel's hash and unpacks it
  into ``gateway-site`` (:mod:`kiro_crew.provisioning_wheels`).

The gateway's own ``site-packages`` stay sealed read-only to children
(``sandbox_startup_seals._resolved_site_package_dir_targets``); provisioning writes here, not
there, so sealing ``site-packages`` whole costs no provisioning.
"""

from __future__ import annotations

import sys
from pathlib import Path

#: The gateway-owned prefix: sealed read-only to sandboxed children, on the gateway's
#: own ``sys.path``. The gateway is its only writer.
GATEWAY_SITE_LEAF = "gateway-site"

#: Where a sandboxed child downloads wheels. Writable to children, never imported.
PROVISIONING_STAGING_LEAF = "provisioning-staging"


def gateway_site_prefix() -> Path:
    """``<data home>/gateway-site``: the sealed root of the gateway's import prefixes."""
    from kiro_crew.config.paths import data_home

    return data_home() / GATEWAY_SITE_LEAF


def gateway_site_dir() -> Path:
    """The prefix for THIS interpreter: ``<data home>/gateway-site/<cache tag>``.

    Keyed by ``sys.implementation.cache_tag`` (``cpython-312``) because the pinned
    wheels are built per Python version: a gateway whose interpreter changes minor
    version starts from an empty prefix and provisions again, instead of finding
    packages built for the previous one. The whole ``gateway-site`` root is
    read-only to sandboxed children.
    """
    tag = sys.implementation.cache_tag or f"py{sys.version_info[0]}{sys.version_info[1]}"
    return gateway_site_prefix() / tag


def provisioning_staging_dir(dist: str = "") -> Path:
    """``<data home>/provisioning-staging``: the child-writable wheel download area.

    With *dist*, the subdirectory one accelerator downloads into, so two provisioning
    steps that run at once never reset or promote each other's wheels.
    """
    from kiro_crew.config.paths import data_home

    root = data_home() / PROVISIONING_STAGING_LEAF
    return root / dist if dist else root


def ensure_gateway_site_on_path() -> Path:
    """Create this interpreter's prefix (:func:`gateway_site_dir`) and put it on
    ``sys.path`` after the main site-packages.

    Called once from the start-of-process hook (:func:`config.paths.ensure_data_home`).
    Idempotent: a second call neither re-creates the directory nor adds a second
    ``sys.path`` entry. Appends plainly -- never :func:`site.addsitedir` -- so the prefix
    only adds an import location; the gateway imports packages the promote step unpacked here, and
    only on demand. The main ``site-packages`` is earlier on the path, so a package the
    gateway ships always wins over one provisioned here. Best-effort on the ``mkdir``:
    a prefix that cannot be created means a later promote fails with a readable error,
    not that start-up should abort.
    """
    prefix = gateway_site_dir()
    try:
        # Owner-only, like every other directory the data home holds.
        prefix.parent.mkdir(mode=0o700, exist_ok=True)
        prefix.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        if not prefix.is_dir():
            return prefix
    entry = str(prefix)
    if entry not in sys.path:
        sys.path.append(entry)
    return prefix
