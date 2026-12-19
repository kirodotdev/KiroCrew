"""The Windows harness mask: host side.

Native Windows has no Kiro Crew sandbox backend, and :func:`kiro_crew.sandbox.detect_backend`
keeps saying so. What this module adds is narrower: a mask for the enforced harnesses
that declare their Windows state folders (``agent_sdk.tool_gate.WINDOWS_MASK_STATE_FOLDERS``),
applied by :mod:`kiro_crew.sandbox_windows_launcher`. The harness runs as a standard user at
Low integrity; the paths on its credential mask carry a label that refuses reads from
below Medium; its project, state and scratch folders carry a Low label.

Two functions, and they answer the same question for the same host:

* :func:`mask_refusal` -- can the mask be applied here, at this tier? The session-start
  refusal, the Agent Harness row and the saves all read it through
  ``tool_gate.sandbox_floor_refusal``.
* :func:`mask_argv` -- the launcher argv for one child of such a harness.

Nothing else on Windows changes: no other spawn reaches this module, and ``wrap_argv``
is not edited. What the mask does and what it leaves open are in the "Windows harness
mask" section of ``docs/system-specs/modules/security.md``.
"""

from __future__ import annotations

import ctypes
import functools
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.config.paths import config_dir
from kiro_crew.sandbox_argv import (
    _LAUNCHER_INTERPRETER_FLAGS,
    _SANDBOX_ARTIFACT_PREFIX,
    _WINDOWS_MASK_PLAN_SUFFIX,
    _ensure_run_dir,
)
from kiro_crew.sandbox_probe import _inside_kirocrew_sandbox
from kiro_crew.sandbox_seals import (
    _default_kiro_hooks_dirs,
    _resolved_kiro_hooks_targets,
    _resolved_kiro_mcp_registry_targets,
)
from kiro_crew.sandbox_tiers import (
    _IN_SANDBOX_LEVEL_VAR,
    _IN_SANDBOX_MARKER,
    _gateway_package_dir,
    _mode_to_level,
    _resolved_kiro_agents_targets,
    effective_sandbox_mode,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

logger = logging.getLogger("kiro_crew.sandbox")

#: ``GetVolumeInformationW`` flag: the volume keeps access lists, so it keeps labels.
_FILE_PERSISTENT_ACLS = 0x00000008
_TOKEN_QUERY = 0x0008


def _launcher_path() -> str:
    """The launcher program, as the file the package holds."""
    return str(Path(launcher.__file__).resolve())


# pragma: no cover: Win32 calls. The Windows CI shards run with --no-cov, so this is
# unmeasurable anywhere; they run it for real (``masked_home`` in the mask tests).
@functools.lru_cache(maxsize=1)
def _host_refusal() -> str:  # pragma: no cover
    """Why this host cannot run a child below the gateway, or ``""``. Windows only.

    Cached: neither the gateway's integrity level nor the profile's volume changes
    while the process lives.
    """
    try:
        advapi32, kernel32 = launcher._win()
        from ctypes import wintypes

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
        ):
            return "Kiro Crew could not read its own access token"
        try:
            rid = launcher.integrity_rid(advapi32, token)
        finally:
            kernel32.CloseHandle(token)
        if rid < launcher.MEDIUM_RID:
            return (
                "this gateway runs below Medium integrity, so there is no lower level "
                "left to run the harness at"
            )
        root = os.path.splitdrive(os.path.realpath(os.path.expanduser("~")))[0] + os.sep
        flags = wintypes.DWORD(0)
        kernel32.GetVolumeInformationW.restype = wintypes.BOOL
        kernel32.GetVolumeInformationW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        if not kernel32.GetVolumeInformationW(
            root, None, 0, None, None, ctypes.byref(flags), None, 0
        ):
            return "Kiro Crew could not read the volume your user folder is on"
        if not flags.value & _FILE_PERSISTENT_ACLS:
            return (
                "your user folder is on a volume that keeps no access lists, so a "
                "credential file there cannot be labelled"
            )
    except Exception:  # noqa: BLE001 -- an unreadable host is not a maskable one
        logger.warning(
            "could not establish whether the Windows harness mask applies", exc_info=True
        )
        return "Kiro Crew could not establish whether it can protect credential files here"
    return ""


def mask_refusal(mode: str) -> str | None:
    """Why the Windows harness mask cannot be applied at *mode*, ``""`` when it can.

    ``None`` off native Windows: there this module has no verdict, and the caller
    keeps the one it had. Blocking on first use (it reads the process token and the
    profile's volume).
    """
    if sys.platform != "win32":
        return None
    if effective_sandbox_mode(mode) == "off":
        return (
            "agent.sandbox is 'off', and its credential files are protected only when "
            "it is not. Set agent.sandbox to 'auto' or 'strict'"
        )
    if _inside_kirocrew_sandbox():
        return "this gateway already runs inside a Kiro Crew sandbox"
    return _host_refusal()


def _resolved(paths: Iterable[str]) -> list[str]:
    """*paths* with links resolved, in order, once each.

    The launcher labels the object a path names and refuses a link, so a credential
    folder that is itself a link is labelled where it really is.
    """
    return list(dict.fromkeys(os.path.realpath(path) for path in paths if os.path.isabs(path)))


def _kiro_cli_folders() -> list[str]:
    """The folders kiro-cli loads hooks, agents and settings from, resolved.

    The agents and hooks folders come from the resolvers the Linux and macOS plan
    seals them with (``sandbox_argv``'s ``kiro_cli_targets``), so a folder one of them
    adds reaches the mask too. The settings folder is the one beside each default
    hooks folder, in the same kiro-cli home. The launcher refuses a folder the harness
    writes that is, holds, or sits in one of these.
    """
    settings = (os.path.join(os.path.dirname(d), "settings") for d in _default_kiro_hooks_dirs())
    return _resolved([*_resolved_kiro_agents_targets(), *_resolved_kiro_hooks_targets(), *settings])


def _kiro_cli_files() -> list[str]:
    """The user MCP registry files kiro-cli loads, resolved.

    A file, not a folder: a link at ``settings/mcp.json`` can lead anywhere, even into
    the user folder, so only a folder that holds the file is refused, never every
    folder beside it.
    """
    return _resolved(_resolved_kiro_mcp_registry_targets())


def mask_argv(
    argv: Sequence[str],
    *,
    mode: str,
    hidden: Iterable[str],
    expose: Iterable[str] = (),
    state: Sequence[Mapping[str, object]],
    other_state: Sequence[Mapping[str, object]] = (),
    write: Iterable[str] = (),
    grant: Iterable[str] = (),
    project: str = "",
) -> tuple[list[str], str]:
    """The launcher argv that runs *argv* behind the mask, and the plan file to remove.

    *hidden* and *expose* are the harness's credential mask and the files inside it
    that stay readable. *state* names the harness's own state folders, *other_state*
    those of every other masked harness. *write* lists the session's own folders (its
    project, its scratch); *grant* the ones among them Kiro Crew created, which an
    elevated gateway makes for administrators only. *project* is the folder the
    session works in, which the launcher refuses when it is, or holds, the user
    folder or the data home. The plan also names the folders this gateway's own
    program runs from (its package, its interpreter's environment) and the folders
    kiro-cli loads hooks, agents and settings from (:func:`_kiro_cli_folders`): a
    folder the harness writes must neither hold one nor sit in one. It must not hold
    a user MCP registry file either (:func:`_kiro_cli_files`).

    Blocking: resolves every path and writes the plan. Raises ``OSError`` when the
    plan cannot be written; nothing starts without it.
    """
    home = os.path.realpath(os.path.expanduser("~"))
    plan = {
        "version": launcher.PLAN_VERSION,
        "hide": _resolved(hidden),
        "expose": _resolved(expose),
        "write": _resolved(write),
        "grant": _resolved(grant),
        "state": [dict(recipe) for recipe in state],
        "other_state": [dict(recipe) for recipe in other_state],
        "project": os.path.realpath(project) if project else "",
        "home": home,
        "data_home": os.path.realpath(str(config_dir())),
        "program": _resolved(
            (_gateway_package_dir(), sys.prefix, sys.base_prefix, os.path.dirname(sys.executable))
        ),
        "kiro_cli": _kiro_cli_folders(),
        "kiro_cli_files": _kiro_cli_files(),
        "set_env": {
            _IN_SANDBOX_MARKER: "1",
            _IN_SANDBOX_LEVEL_VAR: _mode_to_level(effective_sandbox_mode(mode)),
        },
    }
    # Named like the other launch artifacts: the run-directory sweep reclaims it by
    # this prefix and suffix, and ``wrapped_by_crew_sandbox`` reads the prefix off the
    # argv to tell that Kiro Crew's own layer wraps this spawn.
    fd, path = tempfile.mkstemp(
        suffix=_WINDOWS_MASK_PLAN_SUFFIX,
        prefix=f"{_SANDBOX_ARTIFACT_PREFIX}{os.getpid()}_",
        dir=_ensure_run_dir(),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(plan, handle)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return [sys.executable, *_LAUNCHER_INTERPRETER_FLAGS, _launcher_path(), path, *argv], path
