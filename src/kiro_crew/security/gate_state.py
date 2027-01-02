"""What the sensitive-path verdict on a canonical path is made from, as one value to compare.

:func:`paths.is_sensitive_resolved_path` matches a path it does not resolve against sets
built from the home folder, the override variables and the installed apps' declarations. So
its verdict on a given canonical path changes only when one of those sets does. A bulk
reader that keeps what it made from several hundred screened files takes
:func:`canonical_gate_state` before its first verdict, and asks for it again instead of
asking for every verdict again: equal states mean equal verdicts.

:func:`gate_state_decides` names the spellings this does not hold for. Their verdict also
reads the environment or the disk for the path itself, so they are asked one by one.

Nothing here decides anything: every admission still goes through the gate. The state is
built by the gate's own builders, looked up on their owner modules at call time, so a
change of how a set is made reaches the state too. Imported by the skills list and
``memory_history_parts`` only: the
package does not load this module for its other users.
"""

from __future__ import annotations

import os
from typing import Any

from kiro_crew.security import (
    paths,
    paths_lists,
    paths_resolver,
    paths_targets,
    paths_wsl_profiles,
)


def canonical_gate_state() -> tuple[Any, ...]:
    """The sets a canonical path is matched against now. Two equal answers, equal verdicts.

    For a worker thread, like the gate it describes: the anchors are resolved on the calling
    thread. Raises ``PathResolutionStalled`` where the gate would refuse for a stall.
    """
    from kiro_crew.config.paths import scratch_root_override_path_hint

    roots = paths_targets._decision_roots(inline=True)
    homes = paths_targets._home_dir_targets(paths._SENSITIVE_HOME_DIRS, inline=True, roots=roots)
    declared = list(paths_targets._app_credential_mask_rows(inline=True).rows)
    apps = (
        paths_targets._home_dir_targets(declared, inline=True, roots=roots) if declared else set()
    )
    scratch = scratch_root_override_path_hint()
    return (
        homes,
        apps,
        paths_targets._machine_token_targets(inline=True),
        None if scratch is None else os.path.realpath(os.path.expanduser(scratch)),
        paths_wsl_profiles._wsl_fenced_folders(),
    )


def gate_state_decides(resolved: str) -> bool:
    """Whether :func:`canonical_gate_state` alone decides the verdict on *resolved*.

    Not for a spelling the gate may expand (``~``, ``$NAME``, ``%NAME%``), a name only the
    publish-artifact rule matches, a WSL path with a Windows short name, or any path on
    Windows, where the gate also judges the spelling as written.
    """
    return not (
        os.name == "nt"
        or resolved.startswith("~")
        or "$" in resolved
        or "%" in resolved
        or resolved.casefold().endswith(paths_lists._KEYSTONE_ARTIFACT_SUFFIXES)
        or paths_resolver._keeps_short_name(resolved)
    )
