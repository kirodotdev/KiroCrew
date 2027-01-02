"""Crew's overlay on Kiro's ``chat.disableInheritingDefaultResources`` in a workspace ``cli.json``.

The keys it writes, the credential-gated settings read with its retry pause, the
recorded inheritance preference behind :func:`inherits_default_resources`, and the
rollback that restores what the workspace had.

:mod:`kiro_crew.acp.skill_projection` stays the import path and the patch surface; see
:mod:`kiro_crew.acp.skill_projection_parts`.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import (
    discard_replacement,
    on_event_loop,
    replace_with_retry_checked,
    stage_replacement,
)
from kiro_crew.config.paths import kiro_home
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes
from kiro_crew.security import _PATH_RESOLVE_TIMEOUT_SECS

# Logs under the facade's name, which operators and tests filter on.
logger = logging.getLogger("kiro_crew.acp.skill_projection")


_MANAGED_SETTING = "kirocrew.skillDiscovery.inheritFiles"
_INHERIT_SETTING = "chat.disableInheritingDefaultResources"
_INHERIT_SOURCE = "kirocrew.skillDiscovery.inheritSource"
_PREVIOUS_INHERITANCE = "kirocrew.skillDiscovery.previousInheritance"


_ABSENT_SETTINGS = object()

#: Pauses before the retries of a refused ``cli.json`` read, in seconds; the
#: first attempt runs before any of them. A healthy file is refused transiently
#: in two ways: a writer renames a new file over the one that was opened (the
#: descriptor check then names the unlinked inode), which clears on an immediate
#: re-check, and a saturated sensitive-path resolver, which clears once a
#: candidate resolution has had its full budget. No other refusal changes with
#: time inside one call, so more pauses would only delay the fail-closed answer.
_SETTINGS_READ_RETRY_PAUSES: tuple[float, ...] = (0.0, _PATH_RESOLVE_TIMEOUT_SECS)

#: The pause primitive of :func:`_settings`, held as a module attribute so a test
#: can replace it without touching the shared ``time`` module.
_settings_read_sleep = time.sleep


def _read_settings_snapshot(
    path: Path, *, may_pause: bool = True
) -> tuple[dict[str, Any], bytes | None]:
    """Read one Kiro ``cli.json`` and the raw bytes that produced the settings.

    Absence reads ``({}, None)``. The snapshot is those same bytes, so a later
    publication can refuse to replace a file that changed after this read.
    """

    def read_once() -> bytes | object | None:
        if not path.exists():
            return _ABSENT_SETTINGS
        return safe_read_file_bytes(str(path))

    raw = read_once()
    if raw is None and not on_event_loop():
        for pause in _SETTINGS_READ_RETRY_PAUSES:
            if pause and not may_pause:
                break
            if pause:
                _settings_read_sleep(pause)
            raw = read_once()
            if raw is not None:
                break
    if raw is None:
        raise ValueError(f"Cannot read Kiro settings at {path}")
    if not isinstance(raw, bytes):
        # The absence sentinel: the file does not exist.
        return {}, None
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Kiro settings must be an object: {path}")
    return data, raw


def _settings(path: Path, *, may_pause: bool = True) -> dict[str, Any]:
    """Read one Kiro ``cli.json`` through the credential gate; absence reads ``{}``.

    Off the event loop a refused read is retried on
    :data:`_SETTINGS_READ_RETRY_PAUSES`: one immediate re-check, then one pause
    and a final attempt. Every attempt re-runs the whole gate, so a path that
    stays refused still raises. On a thread running an event loop exactly one
    attempt runs, because each attempt is several bounded path resolutions and a
    pause there stalls every session the gateway serves.

    ``may_pause=False`` keeps the immediate re-check but drops the pause, for a
    caller holding a cross-process lock whose contenders give up after the same
    2 s: sleeping there would make a concurrent spawn lose its lock instead.
    """
    data, _snapshot = _read_settings_snapshot(path, may_pause=may_pause)
    return data


def _reread_settings_bytes(path: Path) -> bytes | None:
    """Current ``cli.json`` bytes, or ``None`` when the file is absent.

    A failed re-read raises ``OSError``, never ``PermissionError``, so a rename
    retry stops instead of treating the refusal as another sharing hold.
    """
    try:
        path.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise OSError(f"Cannot re-read Kiro settings at {path}") from exc
    try:
        raw = safe_read_file_bytes(str(path))
    except (OSError, FileTooLargeError) as exc:
        raise OSError(f"Cannot re-read Kiro settings at {path}") from exc
    if isinstance(raw, bytes):
        return raw
    try:
        path.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise OSError(f"Cannot re-read Kiro settings at {path}") from exc
    raise OSError(f"Cannot re-read Kiro settings at {path}")


def _require_settings_snapshot(path: Path, snapshot: bytes | None) -> None:
    """Abort unless *path* still holds the bytes the replacement was built from."""
    current = _reread_settings_bytes(path)
    if current != snapshot:
        raise OSError(f"Kiro settings at {path} changed before publication")


def _publish_settings(path: Path, local: dict[str, Any], snapshot: bytes | None) -> None:
    """Stage *local* and rename it over *path* only while the snapshot still matches.

    The check runs before every rename attempt. A save that lands during the
    backoff leaves the new bytes in place and raises, so projection falls back
    to the authored agents.
    """
    staged = stage_replacement(path, json.dumps(local, indent=2))
    try:
        replace_with_retry_checked(staged, path, lambda: _require_settings_snapshot(path, snapshot))
    except BaseException:
        discard_replacement(staged)
        raise


def _previous_inheritance(settings: dict[str, Any]) -> Any:
    """The native key as *settings* held it before Crew's overlay, as the overlay recorded it."""
    previous = settings.get(_PREVIOUS_INHERITANCE)
    if previous is None:
        # Views prepared before rollback support recorded source and a boolean.
        previous = {
            "present": settings.get(_INHERIT_SOURCE) == "local",
            "value": not settings.get(_MANAGED_SETTING),
        }
    return previous


def _global_native(global_settings: dict[str, Any]) -> Any:
    """The global native key as the user set it; ``None`` when they did not.

    A session whose workspace is the home folder overlays the global file itself:
    that folder's ``.kiro/settings/cli.json`` is the global one. Its native ``true``
    is then Crew's, so the value the overlay recorded beside it decides.
    """
    if not (
        isinstance(global_settings.get(_MANAGED_SETTING), bool)
        and global_settings.get(_INHERIT_SETTING) is True
    ):
        return global_settings.get(_INHERIT_SETTING)
    previous = _previous_inheritance(global_settings)
    if isinstance(previous, dict) and previous.get("present") is True:
        return previous.get("value")
    return None


def _inheritance_preference(
    local: dict[str, Any], global_settings: dict[str, Any]
) -> tuple[bool, Any, bool]:
    """Return ``(inherited, source, overlaid)`` for custom agents in one workspace.

    Once Crew's overlay is in place the native key reads ``true`` whatever the
    user chose, so the recorded preference decides: a ``global`` source follows
    the user's global setting (:func:`_global_native`) and any other source keeps
    the recorded value. Without the overlay, or after the user moves the native
    key off ``true``, the native key decides -- the workspace value when present,
    else the user's global one -- and only the literal ``true`` opts out.
    """
    inherited = local.get(_MANAGED_SETTING)
    source = local.get(_INHERIT_SOURCE)
    if not isinstance(inherited, bool) or local.get(_INHERIT_SETTING) is not True:
        source = "local" if _INHERIT_SETTING in local else "global"
        native = local.get(_INHERIT_SETTING, _global_native(global_settings))
        return native is not True, source, False
    if source == "global":
        return _global_native(global_settings) is not True, source, True
    return inherited, source, True


#: What a Kiro ``cli.json`` that is present but cannot be read raises from
#: :func:`_settings`: a refused or failed read, a malformed or non-object
#: document, an oversized file, a symlink loop (``RuntimeError`` before Python
#: 3.13). Every reader in this package treats these the same way: no projection
#: decision is taken from the file and nothing is written to it.
_UNREADABLE_SETTINGS_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    ValueError,
    RuntimeError,
    RecursionError,
    FileTooLargeError,
)


def default_resources_opt_out(work_dir: str | os.PathLike[str] | None) -> Path | None:
    """The ``cli.json`` whose setting keeps kiro-cli's default resources from a custom
    agent started in *work_dir*, or ``None`` when that agent inherits them.

    The file is the workspace's when its own value decides, else the global one.
    Settings that cannot be read keep inheritance. A workspace on a mapped network
    drive is stored as the share the drive is linked to, so its file is read in
    the drive letter's spelling, the one the file gate admits.
    """
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive

    local_path = None if work_dir is None else Path(work_dir) / ".kiro" / "settings" / "cli.json"
    try:
        global_path = kiro_home() / "settings" / "cli.json"
        global_settings = _settings(global_path)
        local = _settings(Path(_share_as_drive(str(local_path)))) if local_path is not None else {}
    except _UNREADABLE_SETTINGS_ERRORS:
        logger.warning(
            "skill projection: Kiro settings unreadable; keeping inherited resources",
            exc_info=True,
        )
        return None
    inherited, source, _overlaid = _inheritance_preference(local, global_settings)
    if inherited:
        return None
    return local_path if source == "local" and local_path is not None else global_path


def inherits_default_resources(work_dir: str | os.PathLike[str] | None) -> bool:
    """Whether a custom agent started in *work_dir* inherits kiro-cli's default resources.

    Those defaults are global and workspace steering, ``AGENTS.md`` and the
    global and workspace skill trees. This is the read-only twin of the decision
    :func:`prepare_native_skill_projection` makes, for callers that must mirror
    what the native agent loads. Settings
    that cannot be read keep inheritance, which is how those callers behaved
    before they asked.
    """
    return default_resources_opt_out(work_dir) is None


def _restore_inheritance(path: Path, local: dict[str, Any], snapshot: bytes | None) -> None:
    """Undo only our overlay; a changed or removed native setting wins."""
    inherited = local.get(_MANAGED_SETTING)
    source = local.get(_INHERIT_SOURCE)
    if not isinstance(inherited, bool) or source not in ("local", "global"):
        return
    previous = _previous_inheritance(local)
    if (
        not isinstance(previous, dict)
        or not isinstance(previous.get("present"), bool)
        or (previous["present"] and "value" not in previous)
    ):
        raise ValueError(f"Cannot restore Crew's inheritance overlay at {path}")
    if local.get(_INHERIT_SETTING) is True:
        if previous["present"]:
            local[_INHERIT_SETTING] = previous["value"]
        else:
            local.pop(_INHERIT_SETTING, None)
    for key in (_MANAGED_SETTING, _INHERIT_SOURCE, _PREVIOUS_INHERITANCE):
        local.pop(key, None)
    _publish_settings(path, local, snapshot)
