"""Which data home the INSTALLED service definition runs on.

``kirocrew service disable`` leaves a user-stop mark in the caller's data home.
The mark only does anything when the service reads that same home. While the
service is up the live port proves it (:mod:`kiro_crew.kept_grants`). A
crash-looping unit has no listener to ask, so this module reads the answer from
what the service manager will run. On Linux the manager is asked, through
``gateway_restart._systemd_show``: its loaded ``Environment`` (drop-ins merged,
specifiers expanded), then its ``EnvironmentFiles``, whose files are read in
order and override ``Environment``, and last its ``UnsetEnvironment``, which
systemd applies after both: a home the unit unsets is not proven, so it is
refused. On macOS it is the plist's
``EnvironmentVariables``. Never the caller's environment, which says only where
the caller is.

Only the scopes ``service disable`` stops are read: a unit of ours that the
manager has ``loaded``. A masked unit, an alias of another unit and a scope with
no unit are skipped, as disable skips them. A definition that cannot be read or
parsed is a refusal, never a pass. Windows has no service here.

shortcut: an ``EnvironmentFiles`` entry with a wildcard, and a line in such a
file that continues with a backslash, are refused rather than expanded; expand
them with systemd's rules if a unit needs them.

shortcut: the manager's own environment (``systemctl set-environment``,
``environment.d``) is not read, so a home set only there is not seen; it is an
accepted limit of the proof. Read ``systemctl show-environment`` if a unit
needs it.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

from kiro_crew.config.paths import CONFIG_DIR_LEAF, KIRO_BASE_DIR_NAME, _is_unsafe_home
from kiro_crew.service import linux, macos

_IGNORE_ERRORS = " (ignore_errors=yes)"
_NO_IGNORE = " (ignore_errors=no)"


class _Unreadable(Exception):
    """The definition cannot say which data home it runs on."""


#: ``(label, data home or None, why it is None)``; one per installed definition.
Found = tuple[str, "Path | None", str]


def _home_of(env: dict[str, str]) -> Path:
    """The data home a gateway started with *env* resolves, as ``config_dir()`` does."""
    override = env.get("KIROCREW_HOME", "")
    if override:
        # A leading "~" stays as typed in the definition and config_dir() expands it
        # against the service's own HOME, never the caller's. shortcut: "~user" is not
        # expanded and is refused as unreadable, upgrade if an installer ever writes it.
        home_env = env.get("HOME", "")
        if (override == "~" or override.startswith("~/")) and home_env.startswith("/"):
            override = home_env.rstrip("/") + override[1:]
        if not override.startswith("/"):
            raise _Unreadable(f"KIROCREW_HOME={override} is not an absolute path")
        resolved = _resolve(override)
        if not _is_unsafe_home(resolved):
            return resolved
    home = env.get("HOME", "")
    if not home.startswith("/"):
        raise _Unreadable("it sets no absolute HOME")
    return _resolve(Path(home) / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF)


def _resolve(path: Path | str) -> Path:
    """``Path.resolve()``, with a loop or an unreadable parent refused as unreadable."""
    try:
        return Path(path).resolve()
    except (RuntimeError, OSError) as exc:
        raise _Unreadable(f"{path} cannot be resolved ({type(exc).__name__})") from exc


def _present(path: Path | str) -> bool:
    """Whether *path* exists; a probe that cannot tell (permission denied) raises
    :class:`_Unreadable`, so it is refused rather than read as absent."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise _Unreadable(f"{path} cannot be checked ({type(exc).__name__})") from exc
    return True


def _env_file(path: str, env: dict[str, str]) -> None:
    """Apply one ``EnvironmentFile=`` to *env*; raise when it cannot be read."""
    try:
        body = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _Unreadable(f"{path} cannot be read ({type(exc).__name__})") from exc
    for raw in body.splitlines():
        line = raw.strip()
        if line.endswith("\\"):
            raise _Unreadable(f"{path} has a continued line")
        name, eq, val = line.partition("=")
        if line.startswith(("#", ";")) or not eq:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        elif "\\" in val:
            # shortcut: systemd's backslash escapes are not decoded, so an unquoted
            # value that uses one is refused rather than misread; upgrade if a
            # home with an escaped space must be proven.
            raise _Unreadable(f"{path} has a backslash escape in {name.strip()}")
        env[name.strip()] = val


def _loaded_env(props: dict[str, list[str]]) -> dict[str, str]:
    """The environment the manager starts the unit with, from its loaded properties."""
    env: dict[str, str] = {}
    for shown in props.get("Environment", []):
        try:
            words = shlex.split(shown)
        except ValueError as exc:
            raise _Unreadable("its Environment cannot be parsed") from exc
        for word in words:
            name, eq, val = word.partition("=")
            if eq:
                env[name] = val
    for entry in props.get("EnvironmentFiles", []):
        if not entry.strip():
            continue  # the property is empty when the unit has no EnvironmentFile=
        optional = entry.endswith(_IGNORE_ERRORS)
        path = entry.removesuffix(_IGNORE_ERRORS).removesuffix(_NO_IGNORE)
        if not path.startswith("/") or any(c in path for c in "*?["):
            raise _Unreadable(f"its EnvironmentFile {path} is not a plain absolute path")
        if optional and not _present(path):
            continue  # optional and absent: systemd skips it too
        _env_file(path, env)
    # The manager applies UnsetEnvironment last: a bare name drops that variable,
    # a NAME=value entry drops it only when the value is exactly that.
    for shown in props.get("UnsetEnvironment", []):
        try:
            words = shlex.split(shown)
        except ValueError as exc:
            raise _Unreadable("its UnsetEnvironment cannot be parsed") from exc
        for word in words:
            name, eq, val = word.partition("=")
            if not eq or env.get(name) == val:
                env.pop(name, None)
    return env


def systemd_homes() -> list[Found]:
    """One entry per systemd scope whose loaded unit ``service disable`` stops."""
    # Deferred: this module is imported by the CLI before the gateway's own.
    from kiro_crew import gateway_restart

    found: list[Found] = []
    for user in (False, True):
        label = "user unit" if user else "system unit"
        state = linux._unit_state(user=user)
        if state.load is None:
            # Unreachable scope: a unit file at its usual place means one exists.
            usual = linux.user_unit_file_path() if user else linux.UNIT_PATH
            try:
                there = _present(usual)
            except _Unreadable:
                there = True  # cannot tell: treat as installed, so it is refused
            if there:
                found.append((label, None, f"its manager could not be asked ({state.error})"))
            continue
        if state.load != "loaded" or not state.ours:
            continue  # disable does not stop it
        try:
            try:
                props = gateway_restart._systemd_show(user)
            except (gateway_restart._Inconclusive, OSError, subprocess.SubprocessError) as exc:
                raise _Unreadable(f"its manager could not be asked ({exc})") from exc
            if props.get("Id") != [f"{linux.SERVICE_NAME}.service"]:
                raise _Unreadable("its manager answered for another unit")
            found.append((label, _home_of(_loaded_env(props)), ""))
        except _Unreadable as exc:
            found.append((label, None, str(exc)))
    return found


def launchd_homes() -> list[Found]:
    """The installed launchd plist, when there is one."""
    path = macos.PLIST_PATH
    try:
        if not _present(path):
            return []
    except _Unreadable as exc:
        return [("launchd job", None, str(exc))]
    payload = macos._plist_payload(path)
    env = payload.get("EnvironmentVariables") if payload else None
    if not isinstance(env, dict):
        return [("launchd job", None, f"{path} cannot be read as a plist with an environment")]
    try:
        return [("launchd job", _home_of({str(k): str(v) for k, v in env.items()}), "")]
    except _Unreadable as exc:
        return [("launchd job", None, str(exc))]


def refusal(found: list[Found], caller_home: Path) -> str | None:
    """The message that stops ``service disable``, or ``None`` when every
    installed definition runs on *caller_home* (or none is installed)."""
    caller = caller_home.resolve()
    for label, home, why in found:
        if home is None:
            return (
                f"❌ Could not read which data home the installed {label} runs on: {why}. "
                "Without that, a stop from here could leave its kept YOLO and chat trust "
                "on. Make the definition readable by this account, or run kirocrew "
                "service install to write it again, then retry. Nothing was stopped."
            )
        if home != caller:
            return (
                f"❌ The installed {label} runs on data home {home}, but this shell uses "
                f"{caller}. A stop mark left here would not reach it. Run kirocrew "
                f"service disable as the account the service runs as, with "
                f"KIROCREW_HOME={home} (or unset, if that is its default home). "
                "Nothing was stopped."
            )
    return None
