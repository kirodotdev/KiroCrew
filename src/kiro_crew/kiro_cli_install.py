"""Whether this install used Kiro CLI before the upgrade, remembered once per data home.

One behaviour turns on the answer, an entry in ``docs/decisions/``: the MCP
sign-ins the Kiro CLI harness kept are copied into Kiro Crew's vault once
(``kiro-crew-copies-the-mcp-sign-ins-the-kiro-cli-harness-kept``). A
``KIRO_API_KEY`` does not ask: ``agent.kas_api_key_sign_in`` is on by default on
every install (the ``docs/decisions/`` entry
``a-kiro-api-key-signs-kiro-crew-in-on-every-install-unless-the-owner-turned-it-off``).

The live answer is :func:`kiro_crew.kiro_cli_removed_notice.was_kiro_cli_user`,
read from the saved harness choice and the Bots' harness pins. Saving another
``agent.acp_backend`` replaces the saved ``"kiro"`` it reads, so the gateway
remembers a true answer when it starts (:func:`remember`) in an ``O_EXCL`` marker,
and :func:`install_used_kiro_cli` answers the marker or, without one, the live read.

The marker is in ``<data_home>/kas/``, the leaf the sandbox hides from the agent
(``sandbox_leaves``): an agent that could create it could have Kiro Crew copy
kiro-cli's MCP sign-ins into the vault. A linked ``kas`` directory is refused, as the Kiro sign-in store
(``auth.store.TokenStore``) refuses it. Nothing here rewrites a user file.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from kiro_crew.kiro_cli_removed_notice import was_kiro_cli_user
from kiro_crew.platform_compat import is_link_or_junction, make_owner_only_dir

logger = logging.getLogger(__name__)

#: Created once per data home by a gateway start that finds a Kiro CLI install.
MARKER_FILENAME = "used-kiro-cli"


def kas_dir() -> Path:
    """``<data_home>/kas``, where this module and the MCP sign-in copy keep their markers."""
    from kiro_crew.config.paths import data_home

    return data_home() / "kas"


def remembered() -> bool:
    """Whether a gateway start already recorded this install as a Kiro CLI one. Blocking."""
    try:
        directory = kas_dir()
        if is_link_or_junction(directory):
            return False
        return os.path.lexists(directory / MARKER_FILENAME)
    except (OSError, ValueError):
        return False


def create_marker(name: str) -> bool:
    """Create the empty marker *name* in :func:`kas_dir` with ``O_EXCL``. Blocking; never raises.

    True once the marker exists, whoever created it. A linked ``kas`` directory is
    refused before anything is created through it.
    """
    try:
        directory = kas_dir()
        if is_link_or_junction(directory):
            logger.warning("not recording %s: the kas directory is a link", name)
            return False
        make_owner_only_dir(directory)
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return True
    except (OSError, ValueError):
        logger.warning("could not record %s", name, exc_info=True)
        return False
    os.close(fd)
    return True


def remember(config: Any = None) -> bool:
    """Record this install as a Kiro CLI one when it is. True once recorded. Blocking; never raises."""
    if remembered():
        return True
    if not was_kiro_cli_user(config):
        return False
    return create_marker(MARKER_FILENAME)


def install_used_kiro_cli(config: Any = None) -> bool:
    """Whether this install used Kiro CLI: the recorded answer, else the live read.

    *config* is a loaded config the live read may reuse. Blocking; never raises.
    """
    return remembered() or was_kiro_cli_user(config)
