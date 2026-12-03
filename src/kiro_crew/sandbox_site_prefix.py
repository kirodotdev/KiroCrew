"""The data-home directories that hold provisioned Python packages.

Three directories under the data home, with different sandbox dispositions:

* :func:`gateway_site_prefix` -- ``<data home>/gateway-site``. The gateway unpacks
  verified wheels here and imports from here, so it is **sealed read-only to every
  sandboxed child** (``sandbox_tiers._resolved_gateway_site_targets``) and the gateway
  adds it to its own ``sys.path`` with a plain append. Only the gateway writes it.

* :func:`provisioning_staging_dir` -- ``<data home>/provisioning-staging``. A
  sandboxed child downloads wheels here (the network fetch stays confined). It is
  **writable to sandboxed children** and is **never** on the gateway's ``sys.path``,
  so nothing in it is imported; the gateway verifies each wheel's hash and unpacks it
  into ``gateway-site`` (:mod:`kiro_crew.provisioning_wheels`).

* :func:`app_build_prefix` -- ``<data home>/app-build-site``. The in-process app build
  step installs here. It is writable to sandboxed children and is **never** on the
  gateway's ``sys.path``. Where the gateway should import an app's build output is the
  app runtime's design and is tracked separately; the one rule this module enforces is
  that the app build never writes a directory the gateway imports from.

The gateway's own ``site-packages`` stay sealed read-only to children
(``sandbox_tiers._resolved_site_package_dir_targets``); provisioning writes here, not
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

#: Where the in-process app build installs. Writable to children, never imported.
APP_BUILD_SITE_LEAF = "app-build-site"


def gateway_site_prefix() -> Path:
    """``<data home>/gateway-site``: the sealed prefix the gateway imports from."""
    from kiro_crew.config.paths import data_home

    return data_home() / GATEWAY_SITE_LEAF


def provisioning_staging_dir() -> Path:
    """``<data home>/provisioning-staging``: the child-writable wheel download area."""
    from kiro_crew.config.paths import data_home

    return data_home() / PROVISIONING_STAGING_LEAF


def app_build_prefix() -> Path:
    """``<data home>/app-build-site``: the child-writable app-build install target."""
    from kiro_crew.config.paths import data_home

    return data_home() / APP_BUILD_SITE_LEAF


def ensure_gateway_site_on_path() -> Path:
    """Create the gateway prefix and put it on ``sys.path`` after the main site-packages.

    Called once from the start-of-process hook (:func:`config.paths.ensure_data_home`).
    Idempotent: a second call neither re-creates the directory nor adds a second
    ``sys.path`` entry. Appends plainly -- never :func:`site.addsitedir` -- so the prefix
    only adds an import location; the gateway imports packages the promote step unpacked here, and
    only on demand. The main ``site-packages`` is earlier on the path, so a package the
    gateway ships always wins over one provisioned here. Best-effort on the ``mkdir``:
    a prefix that cannot be created means a later promote fails with a readable error,
    not that start-up should abort.
    """
    prefix = gateway_site_prefix()
    try:
        prefix.mkdir(parents=True, exist_ok=True)
    except OSError:
        if not prefix.is_dir():
            return prefix
    entry = str(prefix)
    if entry not in sys.path:
        sys.path.append(entry)
    return prefix
