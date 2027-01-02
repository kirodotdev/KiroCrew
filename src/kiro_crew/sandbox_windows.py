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
from kiro_crew.sandbox_argv import _LAUNCHER_INTERPRETER_FLAGS
from kiro_crew.sandbox_probe import _inside_kirocrew_sandbox
from kiro_crew.sandbox_run_dir import (
    _SANDBOX_ARTIFACT_PREFIX,
    _WINDOWS_MASK_PLAN_SUFFIX,
    _ensure_run_dir,
)
from kiro_crew.sandbox_seals import (
    _configured_kiro_hooks_dirs,
    _default_kiro_hooks_dirs,
    _resolved_kiro_hooks_targets,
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
_SCRATCH_CACHES = (
    ("npm_config_cache", "npm-cache"),
    ("PIP_CACHE_DIR", "pip-cache"),
    ("UV_CACHE_DIR", "uv-cache"),
)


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


def _unpacked_update_folders() -> list[str]:
    """Where the desktop installer unpacks an update beside the running app: ``.0`` to
    ``.9`` in the install (``website/electron/build/installer-switch.nsh``). What is in
    them becomes the program at the next restart, so it is one already."""
    from kiro_crew.platform.desktop_installer_update import install_dir

    root = install_dir()
    return [str(root / f".{n}") for n in range(10)] if root else []


def _scratch_cache_env(grant: Sequence[str]) -> dict[str, str]:
    if not grant:
        return {}
    try:
        from kiro_crew.config import KiroCrewConfig

        configured = dict(KiroCrewConfig.load().agent.env)
    except Exception:
        logger.debug("agent.env: config unavailable for the mask caches", exc_info=True)
        configured = {}
    named = {name.upper() for name in (*os.environ, *configured)}
    return {
        name: os.path.join(grant[0], leaf)
        for name, leaf in _SCRATCH_CACHES
        if name.upper() not in named
    }


def _kiro_homes() -> list[str]:
    """The Kiro homes (``~/.kiro``, and ``KIRO_HOME`` when it is set), links resolved:
    the folder each default hooks folder sits in."""
    return _resolved(os.path.dirname(d) for d in _default_kiro_hooks_dirs())


def _kiro_cli_folders(configured: Sequence[str] | None = None) -> list[str]:
    """The folders Kiro loads hooks, agents and settings from, links resolved.

    The agents and hooks folders come from the resolvers the Linux and macOS plan
    seals them with (``sandbox_argv``'s ``kiro_cli_targets`` and the configured
    ``agent.kiro_hooks_dir``), so a folder one of them adds reaches the mask too. The
    agents and settings folders of each Kiro home are named as well, so a home whose agents folder the resolvers do not name (``~/.kiro``
    when ``KIRO_HOME`` is set) keeps all three.
    The launcher refuses a folder the harness writes that is, or sits in, one of these,
    or is a Kiro home (:func:`_kiro_homes`).
    """
    folders = [os.path.join(h, name) for h in _kiro_homes() for name in ("agents", "settings")]
    return _resolved(
        [
            *_resolved_kiro_agents_targets(),
            *_resolved_kiro_hooks_targets(),
            *(_configured_kiro_hooks_dirs() if configured is None else configured),
            *folders,
        ]
    )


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
    program runs from (its package, its interpreter's environment): a folder the
    harness writes must neither hold one nor sit in one. It names the folders Kiro
    loads hooks, agents and settings from (:func:`_kiro_cli_folders`), which such a
    folder must neither be nor sit in, and the Kiro homes that hold them, which it must
    not be (:func:`_kiro_homes`). The data-home leaves the mask
    leaves unlabelled (``WINDOWS_MASK_UNHIDDEN_LEAVES``) count as program folders too.
    Its ``ceiling`` lists the policy files the governance variables name that are
    regular files, as their loader spells them and resolved, and its ``own_hosts``
    this machine's own names and addresses, whose drive shares the launcher judges as
    the drive folders they open. Its ``set_env`` points the npm, pip and uv caches
    into the first *grant* folder, each only when neither this environment nor
    ``agent.env`` names it.

    Blocking: resolves every path and writes the plan. Raises ``OSError`` when the
    plan cannot be written; nothing starts without it. Raises
    :class:`~kiro_crew.sandbox_seals.SandboxCeilingUnsealable` when the home folder, a
    hooks folder or the data home on a network volume did not answer within the
    sensitive-path resolver's deadline (:mod:`kiro_crew.sandbox_roots_answer`).
    """
    from kiro_crew.agent_sdk.tool_gate import WINDOWS_MASK_UNHIDDEN_LEAVES
    from kiro_crew.sandbox_roots_answer import (
        refuse_unless_paths_answer,
        refuse_unless_spawn_roots_answer,
    )
    from kiro_crew.security import crew_home_prefixes
    from kiro_crew.security.paths_lists import _POLICY_FILE_ENVS
    from kiro_crew.security.paths_resolver import _own_share_hosts

    # Refuse, within the resolver's bound, when the home folder, a hooks folder or the data
    # home does not answer: the passes below resolve them with no deadline of their own.
    refuse_unless_paths_answer([os.path.expanduser("~")])
    refuse_unless_spawn_roots_answer(str(config_dir()))
    home = os.path.realpath(os.path.expanduser("~"))
    data_home = os.path.realpath(str(config_dir()))
    named = [os.environ.get(env, "").strip() for _leaf, env in _POLICY_FILE_ENVS]
    # Regular files only, checked as the loader spells them: a folder would refuse the start.
    written = [path for path in map(os.path.abspath, filter(None, named)) if os.path.isfile(path)]
    grant = _resolved(grant)
    # One read of the setting for both entries, so a change mid-build cannot refuse
    # one setting's folder and label another's read-only.
    configured = _configured_kiro_hooks_dirs()
    plan = {
        "version": launcher.PLAN_VERSION,
        "hide": _resolved(hidden),
        "expose": _resolved(expose),
        "write": _resolved(write),
        "grant": grant,
        "ceiling": list(dict.fromkeys([*written, *_resolved(written)])),
        "state": [dict(recipe) for recipe in state],
        "other_state": [dict(recipe) for recipe in other_state],
        "project": os.path.realpath(project) if project else "",
        "home": home,
        "data_home": data_home,
        # This machine's own names and addresses: the launcher folds a share on them too.
        "own_hosts": sorted(_own_share_hosts()),
        # The data-home leaves left unlabelled hold programs too, under the active
        # data home and every known spelling of it (a later gateway may use one).
        # Off the hide list, only this keeps a write folder out of them.
        "program": _resolved(
            (
                _gateway_package_dir(),
                sys.prefix,
                sys.base_prefix,
                os.path.dirname(sys.executable),
                *_unpacked_update_folders(),
                *(
                    os.path.join(root, leaf)
                    for root in (data_home, *(os.path.join(home, p) for p in crew_home_prefixes()))
                    for leaf in WINDOWS_MASK_UNHIDDEN_LEAVES
                ),
            )
        ),
        "kiro_cli": _kiro_cli_folders(configured),
        # The configured hooks folder, which a write folder labels read-only: the folder
        # the reader validated, not resolved again, since a junction retargeted since
        # would move the folder the create and label passes act on.
        "kiro_hooks": [path for path in configured[-1:] if os.path.isabs(path)],
        "kiro_home": _kiro_homes(),
        "set_env": {
            _IN_SANDBOX_MARKER: "1",
            _IN_SANDBOX_LEVEL_VAR: _mode_to_level(effective_sandbox_mode(mode)),
            **_scratch_cache_env(grant),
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
