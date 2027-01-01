"""Dropping scratch exports a process inherited from an agent shell.

Split from :mod:`kiro_crew.agent_scratch`, which re-exports both functions and stays
the import path callers use. Each reads that module's names at call time, so a test
that patches one there is seen here. The parent is imported at call time: it imports
this module at its own load.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

from kiro_crew.platform_compat_links import strip_extended_length_prefix

# The records keep the parent module's name, which log filters and caplog key on.
logger = logging.getLogger("kiro_crew.agent_scratch")


def drop_inherited_scratch_env(env: MutableMapping[str, str]) -> tuple[str, ...]:
    """Remove from *env* every scratch export that names a tree under the managed root.

    The gateway's own environment can carry the whole :func:`agent_scratch.scratch_env` set
    of whichever agent shell started it -- a restart run from inside a session
    hands the gateway that session's ``TMPDIR``/``TMP``/``TEMP``,
    ``KIROCREW_SCRATCH`` and ``KIRO_CHAT_LOG_FILE``. Those name a directory
    owned by a pid this gateway is not, which the hourly sweep reclaims once
    that owner is dead and the tree idle; a child that inherits them names a
    dead path for its whole life. A spawn whose own allocation succeeds
    overwrites every key (:func:`agent_scratch.scratch_env`); one whose allocation FAILS
    spawns "with inherited temp", and without this step the inherited temp is
    that dead tree: ``tempfile`` raises ``ENOENT`` and npm spins. The cron
    child has the same guard on the same keys
    (``cron_script_child_env._clean_cron_env``).

    Dropped, not re-pointed: with the key absent the child falls to its own
    platform default (``/tmp``, ``%SystemRoot%\\Temp``), the same place a spawn
    with no inherited temp already lands, and nothing here has to know what
    the platform default is. A value OUTSIDE the managed root is the operator's
    own temp directory and is kept: it is the right inheritance when scratch
    cannot be allocated. Lexical, like every other path rule on a scratch
    name; the root itself counts as under it. The same rule covers the private
    allocations a spawner names beside that set (:data:`agent_scratch._ALLOCATED_ENV_KEYS`).
    Mutates *env*; returns the keys dropped, in :data:`agent_scratch.SCRATCH_ENV_KEYS` order,
    then :data:`agent_scratch._ALLOCATED_ENV_KEYS` order.
    """
    from kiro_crew import agent_scratch

    root = agent_scratch.scratch_root()
    dropped: list[str] = []
    for key in (*agent_scratch.SCRATCH_ENV_KEYS, *agent_scratch._ALLOCATED_ENV_KEYS):
        value = env.get(key)
        if not value:
            continue
        path = Path(value)
        if path == root or root in path.parents:
            del env[key]
            dropped.append(key)
            continue
        # The key only, never the value. Whether the value would count as under
        # the root once both sides lose ``\\?\`` tells a spelling miss from the
        # operator's own temp directory.
        plain = Path(strip_extended_length_prefix(value))
        plain_root = Path(strip_extended_length_prefix(str(root)))
        logger.debug(
            "scratch env kept: key=%s under_root=False equal_after_prefix_strip=%s",
            key,
            plain == plain_root or plain_root in plain.parents,
        )
    return tuple(dropped)


def drop_own_inherited_scratch_env() -> None:
    """At gateway start: :func:`drop_inherited_scratch_env` on this process's own environment.

    ``tempfile`` caches its default directory once per process, so after a drop the
    cache is cleared and re-resolved past the tree, instead of every ``tempfile`` write
    in the gateway raising ``ENOENT`` once the sweep reclaims it. A dropped temp key is
    re-pointed at that default rather than left unset, as ``_clean_cron_env`` does for a
    cron child: a native Windows child with no ``TMP``/``TEMP`` puts its temp files in
    the user's profile directory. A host with no usable temp directory keeps them unset.
    """
    from kiro_crew import agent_scratch

    dropped = agent_scratch.drop_inherited_scratch_env(os.environ)
    if not dropped:
        return
    logger.info("agent-scratch: dropped inherited %s naming the scratch root", ", ".join(dropped))
    tempfile.tempdir = None
    try:
        temp = tempfile.gettempdir()
    except OSError:
        return
    for key in dropped:
        if key in ("TMPDIR", "TMP", "TEMP"):
            os.environ[key] = temp
