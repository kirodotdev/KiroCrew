"""The engine pins a pod's service definition gives it, asked from a caller's process.

A booted pod's environment starts from the service manager: what
``systemctl --user set-environment`` or ``launchctl setenv`` holds, and on
systemd the ``Environment=`` of the pod's unit and its drop-ins. ``boot`` runs
inside that environment; ``pod up`` and ``pod exec`` do not, so they ask here.
The detached backend builds its child environment itself and takes none of these.
"""

from __future__ import annotations

import plistlib
import re
import shlex
import subprocess
from collections.abc import Iterable, Mapping

from kiro_crew.pod import launchd
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

#: ``systemctl`` prints a value with special characters as ``$'...'``.
_ESCAPE_RE = re.compile(r"\\(x[0-9a-fA-F]{2}|[0-7]{3}|.)", re.DOTALL)
#: The two escapes of a double-quoted ``systemctl show`` word that ``shlex`` keeps.
_SHOW_ESCAPE_RE = re.compile(r"(\\\\)|\\([$`])")
_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def _unescape(match: re.Match[str]) -> str:
    code = match.group(1)
    if len(code) == 1:
        return _ESCAPES.get(code, code)
    return chr(int(code[1:], 16) if code[0] == "x" else int(code, 8))


def _manager_value(text: str) -> str:
    """One value of ``systemctl --user show-environment``, unquoted."""
    if text.startswith("$'") and text.endswith("'"):
        return _ESCAPE_RE.sub(_unescape, text[2:-1])
    return text


def _assignments(items: Iterable[str], names: tuple[str, ...]) -> dict[str, str]:
    pairs = (item.partition("=") for item in items)
    return {key: value for key, sep, value in pairs if sep and key in names}


def _systemd_env(
    cfg: PodConfig, name: str, names: tuple[str, ...], plane: Mapping[str, str], *, installed: bool
) -> dict[str, str]:
    """systemd's order: manager, then the unit's ``Environment=``, then its removals."""
    found: dict[str, str] = {}
    manager = rt.systemctl("show-environment")
    if manager.returncode == 0:
        found = {
            key: _manager_value(value)
            for key, value in _assignments(manager.stdout.splitlines(), names).items()
        }
    show = (
        "show",
        "--property=NeedDaemonReload",
        "--property=LoadState",
        "--property=Environment",
        "--property=UnsetEnvironment",
        rt.pod_unit(cfg, name),
    )
    unit = rt.systemctl(*show)
    # ``pod up`` reloads before it starts the pod, so admission reads what will boot.
    if not installed and "NeedDaemonReload=yes" in unit.stdout.splitlines():
        rt.systemctl("daemon-reload")
        unit = rt.systemctl(*show)
    if unit.returncode != 0:
        return {**found, **plane}
    shown: dict[str, list[str]] = {}
    for line in unit.stdout.splitlines():
        prop, _, value = line.partition("=")
        try:
            shown[prop] = shlex.split(_SHOW_ESCAPE_RE.sub(r"\1\2", value))
        except ValueError:
            continue
    if installed and shown.get("LoadState") == ["loaded"]:
        plane = {k: v for k, v in plane.items() if k not in names}
    found.update(plane)
    # The unit file on disk may hold the plane as well as an operator's drop-in.
    found.update(_assignments(shown.get("Environment", []), names))
    for item in shown.get("UnsetEnvironment", []):
        key, sep, value = item.partition("=")
        if not sep or found.get(key) == value:
            found.pop(key, None)
    return found


def _launchd_env(names: tuple[str, ...]) -> dict[str, str]:
    # shortcut: ``getenv`` answers for the caller's launchd domain, which over SSH is
    # not the pod's ``gui/<uid>``; read that domain when a Mac user needs it.
    found: dict[str, str] = {}
    for key in names:
        answer = launchd.launchctl("getenv", key)
        value = answer.stdout.rstrip("\n")
        if answer.returncode == 0 and value:
            found[key] = value
    return found


def _plist_pins(cfg: PodConfig, name: str, names: tuple[str, ...]) -> dict[str, str] | None:
    """Installed pins (possibly empty), or None when the definition is unavailable."""
    try:
        with launchd.plist_path(cfg, name).open("rb") as stream:
            definition = plistlib.load(stream)
    except Exception:  # plistlib raises parser errors of many types on a bad file
        return None
    env = definition.get("EnvironmentVariables", {}) if isinstance(definition, dict) else None
    if not isinstance(env, dict) or any(not isinstance(v, str) for v in env.values()):
        return None
    return {k: env[k] for k in names if k in env}


def service_env(
    cfg: PodConfig,
    name: str,
    names: tuple[str, ...],
    plane: Mapping[str, str],
    *,
    installed: bool = False,
) -> dict[str, str]:
    """*plane* with the *names* pod *name*'s service manager adds to or changes in it.

    For ``pod exec``, *installed* takes engine pins from the existing definition
    instead of the current plane. An unavailable definition leaves the plane in use.
    A manager that cannot be asked adds none: ``pod exec`` also runs where no
    manager answers, and ``boot`` still refuses a root its own pins reject.
    """
    try:
        if rt.IS_MACOS:
            if installed and (pins := _plist_pins(cfg, name, names)) is not None:
                plane = {**{k: v for k, v in plane.items() if k not in names}, **pins}
            return {**_launchd_env(names), **plane}
        if rt.uses_systemd():
            return _systemd_env(cfg, name, names, plane, installed=installed)
    except (OSError, rt.PodError, launchd.LaunchdError, subprocess.SubprocessError):
        pass
    # shortcut: the Windows task's registry environment is not read; add it when a
    # Windows pod needs a system-set pin.
    return dict(plane)
