"""Delete Claude Code's own record of one session.

claude-agent-acp runs the ``claude`` CLI, which keeps a transcript store of its
own that Crew never writes: ``<config dir>/projects/<project>/<sid>.jsonl``, a
sibling ``<sid>/`` directory, and ``<config dir>/file-history/<sid>/`` (the
pre-edit file snapshots). ``<project>`` is the session's working directory with
every character that is not an ASCII letter or digit replaced by ``-``, spelled
from the resolved path, because the CLI names it from its process cwd.

A disposable session (incognito or temporary, a pruned subagent run, a released
continuable conversation) deletes those three paths the way the kiro-cli replay
log is deleted. Nothing here follows a symlink: a linked ``projects``,
``file-history`` or project directory, or a linked leaf, deletes nothing.

It sits behind the agent-SDK boundary so the consumers outside it (the subagent
prune) reach Claude's store, and Claude's provider label, without importing the
ACP layer. :func:`claude_session_dir` spells the sibling directory for a reader:
the subagents' transcripts Claude Code files there are what
``acp.claude_background_calls`` reads. :func:`claude_session_paths` hands the
Storage report the same three paths, behind the same checks, to size and never
to remove.

A harness profile of Claude Code (``agent_sdk.harness_profiles``) keeps its store
under its own ``CLAUDE_CONFIG_DIR``, so the delete and the Storage sizing look
under the base directory and each profile directory (:func:`claude_config_dirs`),
each root with its own symlink and containment checks, and the subagent readers
find a session under whichever of them holds it (:func:`claude_session_dir`).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path

from kiro_crew.acp.claude_settings_sources import claude_config_dir
from kiro_crew.acp.types import PROVIDER_LABEL_CLAUDE
from kiro_crew.providers.cleanup import _is_safe_path

logger = logging.getLogger(__name__)

#: A Claude Code session id is a UUID; anything else is refused before a path is built.
_SESSION_ID_RE = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_PROJECT_NAME_UNSAFE_RE = re.compile(r"[^a-zA-Z0-9]")
#: The CLI keeps a project name of up to this many characters as is. A longer one
#: is cut and given a hash suffix this module does not reproduce, so it is refused.
_PROJECT_NAME_MAX_CHARS = 200


def is_claude_provider_label(provider_type: str | None) -> bool:
    """Whether *provider_type* (a session's provider label) names Claude Code.

    A positive comparison against Claude's own label (harness-parity H5).
    """
    return bool(provider_type) and provider_type == PROVIDER_LABEL_CLAUDE


def claude_project_dir_name(cwd: str) -> str | None:
    """The ``projects/`` entry Claude Code files a session run in *cwd* under.

    ``None`` when *cwd* is empty or the name would be longer than the CLI keeps
    verbatim.
    """
    if not cwd:
        return None
    name = _PROJECT_NAME_UNSAFE_RE.sub("-", os.path.realpath(cwd))
    return name if len(name) <= _PROJECT_NAME_MAX_CHARS else None


def claude_config_dirs() -> tuple[Path, ...]:
    """The gateway's Claude config directory, then each Claude profile's, deduplicated."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
    from kiro_crew.agent_sdk.harness_profiles import profile, profile_ids

    roots: list[Path] = []
    base = claude_config_dir()
    if base is not None:
        roots.append(base)
    for profile_id in profile_ids():
        found = profile(profile_id)
        if found is not None and found.base == ACP_BACKEND_CLAUDE:
            roots.extend(Path(path) for path in found.env.values())
    return tuple(dict.fromkeys(roots))


def claude_session_dir(session_id: str, cwd: str) -> Path | None:
    """``<config dir>/projects/<project>/<sid>``, the directory beside a session's transcript.

    Under the config directory that holds the session (:func:`claude_config_dirs`:
    a harness profile's session lives under the profile's directory), else under
    the gateway's own. Session ids are UUIDs, so at most one store holds one.
    ``None`` when the id is not UUID-shaped, *cwd* is empty or unspellable, or no
    config directory resolves.
    """
    if not isinstance(session_id, str) or not _SESSION_ID_RE.fullmatch(session_id):
        return None
    project_name = claude_project_dir_name(cwd)
    roots = claude_config_dirs()
    if project_name is None or not roots:
        return None
    candidates = [root / "projects" / project_name / session_id for root in roots]
    for candidate in candidates[1:]:
        try:
            if candidate.exists() or candidate.with_name(f"{session_id}.jsonl").exists():
                return candidate
        except OSError:
            continue
    return candidates[0]


def _reason(exc: OSError) -> str:
    """An OSError's reason without the filename its ``str()`` would carry."""
    return exc.strerror or type(exc).__name__


#: One of a session's three paths: the path, the directory it must stay inside, and
#: the fixed label a log line names it by (never the path, which carries the
#: session id and the user's working directory).
_Target = tuple[Path, Path, str]


def _session_targets(
    session_id: str, cwd: str, action: str
) -> tuple[tuple[_Target, ...], bool] | None:
    """The paths Claude Code keeps for *session_id* run in *cwd*, and whether a root refused.

    Three per config directory (:func:`claude_config_dirs`) that passes its own
    checks (:func:`_root_targets`); a root that refuses is skipped, never followed,
    and the second item is then True. ``None`` when the id is not UUID-shaped,
    *cwd* is empty or unspellable, or no config directory resolves. The one gate
    every reader and the delete go through, so what may be sized and what may be
    deleted cannot drift. *action* prefixes the refusal log line.
    """
    if not isinstance(session_id, str) or not _SESSION_ID_RE.fullmatch(session_id):
        return None
    project_name = claude_project_dir_name(cwd)
    roots = claude_config_dirs()
    if project_name is None or not roots:
        return None
    targets: list[_Target] = []
    refused = False
    for root in roots:
        found = _root_targets(root, project_name, session_id, action)
        if found is None:
            refused = True
            continue
        targets.extend(found)
    return tuple(targets), refused


def _root_targets(
    root: Path, project_name: str, session_id: str, action: str
) -> tuple[_Target, ...] | None:
    """The three paths under one config directory, or ``None`` when that root refuses.

    It refuses when ``projects/``, the project directory or ``file-history/`` is a
    symlink, or a path is a symlink or escapes its root.
    """
    projects = root / "projects"
    project = projects / project_name
    history = root / "file-history"
    directories = (
        (projects, "projects directory"),
        (project, "project directory"),
        (history, "file-history directory"),
    )
    targets = (
        (project / f"{session_id}.jsonl", project, "transcript"),
        (project / session_id, project, "session directory"),
        (history / session_id, history, "file-history entry"),
    )
    try:
        for directory, label in directories:
            if directory.is_symlink():
                logger.error("%s: refusing a symlinked %s", action, label)
                return None
        for target, parent, label in targets:
            if target.is_symlink() or not _is_safe_path(target, parent):
                logger.error("%s: refusing the %s", action, label)
                return None
    except OSError as exc:
        logger.warning("%s: cannot inspect the store (%s)", action, _reason(exc))
        return None
    return targets


def delete_claude_session_files(session_id: str, cwd: str) -> bool:
    """Delete Claude Code's transcript files for *session_id* run in *cwd*.

    Returns whether the cleanup completed: ``True`` when every path is gone
    (including one that never existed), ``False`` when the id is not UUID-shaped,
    *cwd* is empty or unspellable, no config directory resolves, a root refused
    (a path is a symlink or escapes its root), or a delete failed. The roots that
    pass are cleaned even when another refuses. A false answer deletes nothing it
    was not sure of, so a caller that retries (the subagent prune) keeps its retry
    record. When none of the paths existed it logs one ``nothing to delete``
    record, so a miss can be told from a real delete.
    """
    found = _session_targets(session_id, cwd, "claude transcript cleanup")
    if found is None:
        return False
    targets, refused = found
    succeeded = not refused
    deleted = False
    for target, _parent, label in targets:
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            deleted = True
        except FileNotFoundError:
            continue
        except OSError as exc:
            succeeded = False
            logger.warning(
                "claude transcript cleanup: failed to delete the %s (%s)", label, _reason(exc)
            )
    if succeeded and not deleted:
        logger.info("claude transcript cleanup: nothing to delete")
    return succeeded


def claude_session_paths(session_id: str, cwd: str) -> tuple[Path, ...]:
    """The paths :func:`delete_claude_session_files` would delete, for a reader.

    Behind the same checks, so a path the delete would refuse is never returned:
    ``()`` when the id is not UUID-shaped, *cwd* is empty or unspellable or no
    config directory resolves, and no path under a root whose component is a
    symlink or escapes it. A path is returned whether or not it exists; nothing
    here lists a directory.
    """
    found = _session_targets(session_id, cwd, "claude transcript sizing")
    return () if found is None else tuple(target for target, _parent, _label in found[0])


__all__ = [
    "PROVIDER_LABEL_CLAUDE",
    "claude_config_dirs",
    "claude_project_dir_name",
    "claude_session_paths",
    "claude_session_dir",
    "delete_claude_session_files",
    "is_claude_provider_label",
]
