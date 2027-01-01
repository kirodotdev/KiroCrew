"""Refuse a spawn whose hooks folders or data home do not answer, within the resolver's bound.

Every launcher walks each Kiro home's hooks folder, the configured hooks folder and the data
home before the plan exists (``realpath``, ``lstat``, ``mkdir``), and the Windows mask the
home folder too, in this thread and with no deadline. A share there that does not answer
would hold the spawn for as long as the share does, and every later spawn behind it. So the
launchers first ask the sensitive-path resolver
(:func:`kiro_crew.security.paths_resolver._run_resolution_bounded`) to resolve each of those
folders, spelled as written, in its child and under its deadline, and refuse the spawn when
that resolution stalled in the filesystem. On Windows only folders known to be on network
volumes are probed, because a miss on any other volume cannot refuse the spawn.

This is a check before the walks, not a bound on them: a share that stops answering after
it answered here still holds the walk.

Only a stall this check saw refuses, and only when the resolver read its child waiting in a
filesystem syscall at the deadline (Linux's ``/proc``), or, on Windows, which gives no such
sample, when the folder sits on a network volume (a share, or a drive letter mapped to one),
where a hung server is what holds a lookup that long. The drive table is read for the folder
as written, so a local folder that links onto a share counts as local. Elsewhere with no
sample (a local Windows disk, macOS, an unmapped architecture, a child it could not read) a
slow child and a hung share look the same, so the spawn goes on as before. The cooldown that
stall opened then refuses every spawn root under the same prefix without asking the share,
naming the folder that stalled, until it lapses and the roots are asked afresh; a re-probe
the resolver defers re-arms it and still refuses. A cooldown some other path opened or
extended, and a miss that says nothing about the share (no free child, a child on the CPU, a
child fault), let the spawn go on.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterable
from pathlib import Path

from kiro_crew.terminal_safe import safe_terminal_line

logger = logging.getLogger(__name__)

# The resolver's cooldown entry (``paths_resolver._path_resolve_degraded``) for each prefix
# whose cooldown a spawn root's own stall here opened, as it stood right after that stall,
# and the spawn root that stalled. A cooldown refuses a spawn only while the prefix still
# holds that same entry: one another path opened or extended since, or one under another
# prefix, lets the spawn go on.
_STALLED_PREFIXES: dict[str, tuple[tuple[float, int], str]] = {}
_STALLED_PREFIXES_LOCK = threading.Lock()


def refuse_unless_paths_answer(paths: Iterable[str]) -> list[str]:
    """Raise :class:`~kiro_crew.sandbox_seals.SandboxCeilingUnsealable` naming the first of
    *paths* whose resolution stalled in the filesystem, or, when its prefix is still in the
    cooldown such a stall opened, the root that stalled; otherwise return the paths that
    answered. Each path is resolved on its own, so a stall is charged to its own prefix."""
    # Call-time imports: the security package is heavy, and the launchers that call this
    # load before it.
    from kiro_crew import platform_compat
    from kiro_crew.sandbox_seals import SandboxCeilingUnsealable
    from kiro_crew.security import paths_resolver
    from kiro_crew.security.paths_resolver import PathResolutionStalled, StallCause

    answered: list[str] = []
    for path in dict.fromkeys(paths):
        # Windows cannot identify the syscall behind a missed deadline. Only a network
        # volume makes that miss actionable; probing any other volume can only open a
        # cooldown that unrelated path checks then inherit.
        if platform_compat.IS_WINDOWS and platform_compat.path_volume_is_remote(path) is not True:
            answered.append(path)
            continue
        prefix = paths_resolver._stall_prefix(path)
        with paths_resolver._path_resolve_lock:
            before = paths_resolver._path_resolve_degraded.get(prefix)
        try:
            paths_resolver._run_resolution_bounded(
                path, lambda expanded: paths_resolver._realpaths_or_none([expanded])
            )
        except PathResolutionStalled as exc:
            with paths_resolver._path_resolve_lock:
                entry = paths_resolver._path_resolve_degraded.get(exc.prefix)
            # The resolver charges a full-deadline miss it could not sample as a stall too, so
            # a slow child on a busy host would otherwise refuse every spawn under its prefix.
            seen_stalling = exc.cause == StallCause.FILESYSTEM_STALL and (
                # Windows gives no sample; its drive table names a share without opening it.
                exc.sampled_in_filesystem
                or platform_compat.path_volume_is_remote(path) is True
            )
            with _STALLED_PREFIXES_LOCK:
                recorded_entry, stalled = _STALLED_PREFIXES.get(exc.prefix, (None, path))
                # A deferred re-probe re-arms the cooldown the recorded stall earned
                # and observes nothing, so the entry it writes is still this check's.
                deferred_own = (
                    exc.cause == StallCause.REPROBE_DEFERRED
                    and before is not None
                    and recorded_entry == before
                )
                stalled_here = (
                    seen_stalling
                    or deferred_own
                    or (
                        exc.cause == StallCause.COOLDOWN_OPEN
                        and entry is not None
                        and recorded_entry == entry
                    )
                )
                if seen_stalling:
                    stalled = path
                if entry is not None and (seen_stalling or deferred_own):
                    _STALLED_PREFIXES[exc.prefix] = (entry, stalled)
            if not stalled_here:
                logger.debug("spawn root %s went unresolved: %s", path, exc.cause)
                continue
            raise SandboxCeilingUnsealable(
                f"{safe_terminal_line(stalled)} did not answer within the sandbox's deadline "
                f"(the filesystem under {safe_terminal_line(exc.prefix)} stalled), so the "
                "sandbox cannot be built. Refusing the spawn; it can start once that "
                "filesystem answers again."
            ) from exc
        with _STALLED_PREFIXES_LOCK:
            # Only the record this answer outdates: a stall another spawn recorded
            # while this path was being asked stays.
            if _STALLED_PREFIXES.get(prefix, (None, ""))[0] == before:
                _STALLED_PREFIXES.pop(prefix, None)
        answered.append(path)
    return answered


def refuse_unless_spawn_roots_answer(data_home: str) -> None:
    """:func:`refuse_unless_paths_answer` for what both launchers walk: *data_home*, each
    Kiro home's hooks folder and the configured ``agent.kiro_hooks_dir``, all spelled
    without touching the filesystem. The setting is read from the data home, so only
    when the data home answered here."""
    hooks = [os.path.join(str(Path.home()), ".kiro", "hooks")]
    if override := os.environ.get("KIRO_HOME"):
        hooks.append(os.path.join(os.path.expanduser(override), "hooks"))
    if data_home in refuse_unless_paths_answer([data_home, *hooks]):
        refuse_unless_paths_answer(_configured_hooks_as_written())


def _configured_hooks_as_written() -> list[str]:
    """The configured hooks folder as written, absolutized, or nothing when unset or
    rejected without a lookup."""
    try:
        from kiro_crew import agent  # call time: loads after the sandbox modules
        from kiro_crew.config.paths import (
            kiro_hooks_dir_as_written,
            kiro_hooks_dir_has_parent_segment,
        )

        value = ((agent._load_json(agent._mc_config_path()) or {}).get("agent") or {}).get(
            "kiro_hooks_dir"
        )
        # A setting with a ``..`` segment is rejected before any lookup, and the reader
        # falls back to the default folder, which is probed already.
        if isinstance(value, str) and value and not kiro_hooks_dir_has_parent_segment(value):
            return [str(kiro_hooks_dir_as_written(value))]
    except Exception:  # noqa: BLE001 -- the launch reads the setting again and decides there
        logger.debug("could not read the configured hooks folder to probe", exc_info=True)
    return []
