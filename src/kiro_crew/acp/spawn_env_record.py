"""The one DEBUG line an agent host spawn writes about the environment it hands over.

The child's environment is assembled in many steps (``acp.launch.launch``), and a
missing ``SystemRoot``, proxy or profile variable reads as a network, crypto or
auth fault in the child. This line records counts and whether each name of a
fixed watch list is set, so such a loss shows in a log without rebuilding the
spawn. It never writes a value, and never a name outside :data:`WATCHED_NAMES`:
an owner's variable names can identify a service and these logs travel in
support bundles.

Every field describes the environment handed to the spawn. Under a sandbox the
spawned command is the launcher, whose own ``scrub_env`` adds and drops names
before the host starts, so the host's own count can differ. A macOS spawn pinned
to a directory descriptor also drops unsafe ``PATH`` entries after this line:
``launcher_input_path_entries`` counts the ``PATH`` before that screen.
"""

from __future__ import annotations

import logging
import os
from typing import Mapping

#: The names whose presence the line reports, in this order.
WATCHED_NAMES: tuple[str, ...] = (
    "SystemRoot",
    "WINDIR",
    "ComSpec",
    "PATHEXT",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "AWS_PROFILE",
)


def spawn_env_summary(
    env: Mapping[str, str],
    *,
    scrubbed: int,
    from_agent_env: int,
    from_extra_env: int,
    fold_case: bool,
) -> str:
    """The record of ``env``: counts and ``set``/``absent`` per watched name.

    ``fold_case`` matches names without case, as Windows resolves them. A proxy
    name also matches its lower-case spelling, which clients read on every OS.
    """
    names = {name.upper() for name in env} if fold_case else set(env)
    names |= {name for name in WATCHED_NAMES if name.endswith("_PROXY") and name.lower() in env}
    path = next(
        (value for name, value in env.items() if (name.upper() if fold_case else name) == "PATH"),
        "",
    )
    path_entries = sum(1 for entry in path.split(os.pathsep) if entry)
    watch = " ".join(
        f"{name}:{'set' if (name.upper() if fold_case else name) in names else 'absent'}"
        for name in WATCHED_NAMES
    )
    return (
        f"launcher_input_names={len(env)} scrubbed={scrubbed} "
        f"from_agent_env={from_agent_env} from_extra_env={from_extra_env} "
        f"launcher_input_path_entries={path_entries} watch={watch}"
    )


def log_spawn_env(
    logger: logging.Logger,
    env: Mapping[str, str],
    *,
    scrubbed: int,
    from_agent_env: int,
    from_extra_env: int,
    fold_case: bool,
) -> None:
    """Write the spawn's one ``agent spawn env:`` line at DEBUG."""
    if not logger.isEnabledFor(logging.DEBUG):
        return
    logger.debug(
        "agent spawn env: %s",
        spawn_env_summary(
            env,
            scrubbed=scrubbed,
            from_agent_env=from_agent_env,
            from_extra_env=from_extra_env,
            fold_case=fold_case,
        ),
    )
