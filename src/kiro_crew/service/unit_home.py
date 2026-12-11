"""Which data home the INSTALLED service definition runs on.

``kirocrew service disable`` leaves a user-stop mark in the caller's data home.
The mark only does anything when the service reads that same home. While the
service is up the live port proves it (:mod:`kiro_crew.kept_grants`). A
crash-looping unit has no listener to ask, so this module reads the answer from
the definition the service manager will run: the systemd unit file, its drop-ins
and its ``EnvironmentFile=``, or the launchd plist's ``EnvironmentVariables``.
Never the caller's environment, which says only where the caller is.

A definition that cannot be found, read or parsed is a refusal, never a pass.
Windows has no service here, so nothing is read there.

shortcut: systemd ``%`` specifiers other than ``%%`` and the ``EnvironmentFile=``
quoting rules beyond one pair of quotes are not expanded. A value that uses them
shows up as a different home and is refused; upgrade if units start to use them.
"""

from __future__ import annotations

import shlex
from pathlib import Path

from kiro_crew.config.paths import CONFIG_DIR_LEAF, KIRO_BASE_DIR_NAME, _is_unsafe_home
from kiro_crew.service import linux, macos


class _Unreadable(Exception):
    """The definition cannot say which data home it runs on."""


#: ``(label, data home or None, why it is None)``; one per installed definition.
Found = tuple[str, "Path | None", str]


def _home_of(env: dict[str, str]) -> Path:
    """The data home a gateway started with *env* resolves, as ``config_dir()`` does."""
    override = env.get("KIROCREW_HOME", "")
    if override:
        if not override.startswith("/"):
            raise _Unreadable(f"KIROCREW_HOME={override} is not an absolute path")
        resolved = Path(override).resolve()
        if not _is_unsafe_home(resolved):
            return resolved
    home = env.get("HOME", "")
    if not home.startswith("/"):
        raise _Unreadable("it sets no absolute HOME")
    return (Path(home) / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF).resolve()


def _read(path: Path | str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _Unreadable(f"{path} cannot be read ({type(exc).__name__})") from exc


def _systemd_env(texts: list[str]) -> dict[str, str]:
    """The environment the unit text sets: ``Environment=`` lines in order, then
    each ``EnvironmentFile=``, which systemd applies after them."""
    env: dict[str, str] = {}
    files: list[str] = []
    for text in texts:
        for raw in text.splitlines():
            key, sep, value = raw.strip().partition("=")
            if not sep:
                continue
            value = value.strip()
            if key == "Environment":
                if not value:
                    env.clear()
                    continue
                try:
                    tokens = shlex.split(value.replace("%%", "%"))
                except ValueError as exc:
                    raise _Unreadable("an Environment= line cannot be parsed") from exc
                for token in tokens:
                    name, eq, val = token.partition("=")
                    if eq:
                        env[name] = val
            elif key == "EnvironmentFile":
                if value:
                    files.append(value)
                else:
                    files.clear()
    for entry in files:
        path = entry.lstrip("-")
        try:
            body = _read(path)
        except _Unreadable:
            if entry.startswith("-") and not Path(path).exists():
                continue  # the unit marks it optional and it is absent
            raise
        for raw in body.splitlines():
            line = raw.strip()
            name, eq, val = line.partition("=")
            if line.startswith(("#", ";")) or not eq:
                continue
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                val = val[1:-1]
            env[name.strip()] = val
    return env


def systemd_homes() -> list[Found]:
    """One entry per systemd scope that holds a ``kirocrew.service``."""
    found: list[Found] = []
    for user in (False, True):
        label = "user unit" if user else "system unit"
        state = linux._unit_state(user=user)
        if state.load is None:
            # Unreachable scope: a unit file at its usual place means one exists.
            usual = linux.user_unit_file_path() if user else linux.UNIT_PATH
            if usual.is_file():
                found.append((label, None, f"its manager could not be asked ({state.error})"))
            continue
        if state.load == "not-found":
            continue
        try:
            if not state.ours or not state.fragment:
                raise _Unreadable("the manager names no unit file of this service for it")
            paths = [state.fragment]
            drop_ins = linux._loaded_property("DropInPaths", user=user) or ""
            paths += drop_ins.split()
            found.append((label, _home_of(_systemd_env([_read(p) for p in paths])), ""))
        except _Unreadable as exc:
            found.append((label, None, str(exc)))
    return found


def launchd_homes() -> list[Found]:
    """The installed launchd plist, when there is one."""
    path = macos.PLIST_PATH
    if not path.exists():
        return []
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
