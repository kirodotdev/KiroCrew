"""Harness profiles: a second sign-in of a built-in harness under its own id.

An owner declares a profile in ``agent.harness_profiles``::

    {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": "~/.claude-work"}}}

and names ``claude-work`` wherever a backend id is taken (``agent.acp_backend``,
``agents.<name>.acp_backend``, ``spawn_run(backend=...)``,
``session_create(backend=...)``).

A profile id is a selection spelling, never a backend identity. The selection
gates translate it to its base first (:func:`base_of`), so every capability,
routing, sandbox and parity reader sees the base. Its one effect is the base's
config-location variable, merged into the child's ``extra_env`` by the provider
factory (:func:`profile_env`). The profile's directory is anchored on the read
and write gate floor like a gateway-level override of that variable
(:func:`fenced_profile_roots`).

The table is installed once per process, from the first config load
(:func:`install`), so a change takes effect at the next gateway start.

A leaf module: nothing from ``kiro_crew.config``, ``kiro_crew.acp`` or
``kiro_crew.platform`` is imported at module scope, so the config loader and the
selection gate can call it from inside ``KiroCrewConfig.load()``.
"""

from __future__ import annotations

import logging
import ntpath
import os
import posixpath
import re
import shlex
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKENDS_KNOWN,
    STORED_BACKEND_KIRO,
)

logger = logging.getLogger(__name__)

#: Per base harness, the variables a profile of it must set: exactly the base's own
#: config-location variable. A positive table: a base not listed takes no profile.
PROFILE_ENV_ALLOWLIST: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {ACP_BACKEND_CLAUDE: ("CLAUDE_CONFIG_DIR",)}
)

#: Per base harness, the program its sign-in command runs.
_SIGN_IN_PROGRAMS: Mapping[str, str] = MappingProxyType({ACP_BACKEND_CLAUDE: "claude"})

#: The directory each allowlisted variable names when it is unset, under ``~``.
_BASE_DEFAULT_DIRS: Mapping[str, str] = MappingProxyType({"CLAUDE_CONFIG_DIR": "~/.claude"})

_PROFILE_ID_RE = re.compile(r"[a-z][a-z0-9-]{1,31}")

_FIELD = "agent.harness_profiles"


@dataclass(frozen=True)
class HarnessProfile:
    """One installed profile: its id, its base harness and its expanded env."""

    id: str
    base: str
    env: Mapping[str, str] = field(default_factory=dict)
    #: The home directory with links resolved, read when *env* was: its paths are
    #: resolved too, so a home behind a link still matches them.
    resolved_home: str = ""


#: The installed table; ``None`` until the first :func:`install`.
_installed: Mapping[str, HarnessProfile] | None = None


def _fold(path: str) -> str:
    """*path* compared as a case-insensitive volume (the macOS default) would.

    Case and Unicode form are folded on every platform, as the read gate folds its
    targets: on a case-sensitive volume it only refuses a second spelling that
    differs by case alone.
    """
    return unicodedata.normalize("NFC", os.path.normcase(path)).casefold()


def _norm_dir(path: str) -> str:
    """*path*'s identity for comparison: links resolved, then :func:`_fold`.

    Resolved, so a symlink alias of another profile's directory (or of the base
    default, the gateway's own directory or the data home) is the same directory.
    """
    return _fold(os.path.realpath(path))


def _directory_or_creatable(path: str) -> bool:
    """Whether *path* is a directory, or its nearest existing ancestor is one."""
    probe = path
    while not os.path.lexists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return False
        probe = parent
    return os.path.isdir(probe)


def _is_inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


def _data_home_dir() -> str | None:
    try:
        from kiro_crew.config.paths import data_home

        return _norm_dir(os.fspath(data_home()))
    except Exception:  # noqa: BLE001 - no resolvable home leaves the rule unchecked
        logger.debug("harness profiles: data home unresolvable", exc_info=True)
        return None


def _lexical_entry(profile_id: object, entry: object) -> tuple[str, dict[str, str]]:
    """``(base, {name: ~-expanded absolute path})`` for a well-formed entry; else ``ValueError``.

    No filesystem call, so the read gate's anchor resolution can read it on the
    event loop (:func:`_live_roots`).
    """
    key = f"{_FIELD}.{profile_id}"
    if not isinstance(profile_id, str) or not _PROFILE_ID_RE.fullmatch(profile_id):
        raise ValueError(
            f"{key}: a profile id is 2 to 32 lowercase letters, digits and '-', "
            "starting with a letter"
        )
    if profile_id in ACP_BACKENDS_KNOWN or profile_id == STORED_BACKEND_KIRO:
        raise ValueError(f"{key}: a profile id cannot be a built-in harness id")
    if not isinstance(entry, Mapping) or set(entry) != {"base", "env"}:
        raise ValueError(f"{key}: must be an object with exactly the keys 'base' and 'env'")
    base = entry["base"]
    if not isinstance(base, str) or base not in PROFILE_ENV_ALLOWLIST:
        allowed = ", ".join(sorted(PROFILE_ENV_ALLOWLIST))
        raise ValueError(f"{key}.base: must be one of: {allowed}")
    env = entry["env"]
    names = PROFILE_ENV_ALLOWLIST[base]
    if not isinstance(env, Mapping) or set(env) != set(names):
        raise ValueError(f"{key}.env: must set exactly {', '.join(names)} for base {base!r}")
    paths: dict[str, str] = {}
    for name in names:
        value = env[name]
        path = os.path.expanduser(value) if isinstance(value, str) else ""
        if not path or not os.path.isabs(path):
            raise ValueError(
                f"{key}.env.{name}: must be an absolute path (a leading ~ is expanded)"
            )
        # Verbatim: a lexical fold of ``link/..`` would name another directory.
        paths[name] = path
    return base, paths


def _check_entry(
    profile_id: object, entry: object, taken: dict[str, str]
) -> tuple[str, dict[str, str]]:
    """``(base, resolved env)`` for one entry, or raise ``ValueError`` naming the rule.

    *taken* maps each directory already claimed by an earlier entry (normalised) to
    that entry's id; this entry's directories are added to it. Blocking: it resolves
    each directory, so it runs at the first config load and in the write normalizers.
    """
    base, paths = _lexical_entry(profile_id, entry)
    expanded: dict[str, str] = {}
    data_home = _data_home_dir()
    for name, path in paths.items():
        leaf = f"{_FIELD}.{profile_id}.env.{name}"
        # Resolved once: the child gets the directory the checks below judged.
        resolved = os.path.realpath(path)
        if not _directory_or_creatable(resolved):
            raise ValueError(f"{leaf}: must be a directory, or a path one can be created at")
        spelled = _fold(resolved)
        if spelled == _norm_dir(os.path.expanduser(_BASE_DEFAULT_DIRS[name])):
            raise ValueError(f"{leaf}: is the base harness's own default directory")
        # Judged as the child reads it: Claude Code joins a relative value, a
        # leading ``~`` included, to each chat's folder, so no comparison here can
        # prove this profile does not share it.
        gateway = os.environ.get(name, "")
        if gateway and not os.path.isabs(gateway):
            raise ValueError(
                f"{leaf}: the gateway's own {name} is relative; make it absolute first"
            )
        if gateway and spelled == _norm_dir(gateway):
            raise ValueError(f"{leaf}: is the directory the gateway's own {name} names")
        if spelled in taken:
            raise ValueError(f"{leaf}: is the directory of profile {taken[spelled]!r}")
        if data_home is not None and _is_inside(spelled, data_home):
            raise ValueError(f"{leaf}: cannot be inside the Kiro Crew data home")
        taken[spelled] = str(profile_id)
        expanded[name] = resolved
    return base, expanded


def validate_harness_profiles(raw: object) -> dict[str, dict]:
    """The table to store for an ``agent.harness_profiles`` write; raise ``ValueError``.

    The one write-time rule, shared by ``kirocrew config set`` and the config
    route. The message names the offending key and the rule. The stored table is
    the written one, unexpanded, so a ``~`` stays portable.
    """
    if not isinstance(raw, Mapping):
        raise ValueError(f"{_FIELD}: must be an object of profile id -> profile")
    taken: dict[str, str] = {}
    for profile_id, entry in raw.items():
        _check_entry(profile_id, entry, taken)
    return {str(k): {"base": v["base"], "env": dict(v["env"])} for k, v in raw.items()}


def parse_harness_profiles(raw: object, *, warn: bool = True) -> dict[str, HarnessProfile]:
    """The valid entries of a loaded ``agent.harness_profiles``; never raises.

    An invalid entry is dropped with one warning naming its id and the rule (none
    when *warn* is false), so a hand edit never stops the load; the valid entries
    are kept.
    """
    if raw is None or raw == {}:
        return {}
    if not isinstance(raw, Mapping):
        if warn:
            logger.warning("Ignoring %s: must be an object of profile id -> profile", _FIELD)
        return {}
    out: dict[str, HarnessProfile] = {}
    taken: dict[str, str] = {}
    # Resolved with the directories below, which are resolved too.
    home = os.path.realpath(os.path.expanduser("~"))
    for profile_id, entry in raw.items():
        try:
            base, env = _check_entry(profile_id, entry, taken)
        except ValueError as exc:
            if warn:
                logger.warning("Ignoring harness profile %r: %s", profile_id, exc)
            continue
        out[str(profile_id)] = HarnessProfile(
            str(profile_id), base, MappingProxyType(env), resolved_home=home
        )
    return out


def install(profiles: Mapping[str, HarnessProfile]) -> None:
    """Install the process's profile table; only the first call per process counts."""
    global _installed
    if _installed is not None:
        return
    _installed = MappingProxyType(dict(profiles))


def install_once(raw: object) -> None:
    """Parse and install *raw* while no table is installed; later loads do nothing.

    A config reload never reaches the resolving parse, so no load after the first
    touches a profile directory.
    """
    if _installed is None:
        install(parse_harness_profiles(raw))


def _reset_for_tests() -> None:
    global _installed, _file_roots, _snapshot_roots
    _installed = None
    _file_roots = None
    _snapshot_roots = None


def _table() -> Mapping[str, HarnessProfile]:
    return _installed if _installed is not None else {}


def profile(value: object) -> HarnessProfile | None:
    """The installed profile *value* names, else ``None``."""
    return _table().get(value) if isinstance(value, str) else None


def base_of(value: object) -> object:
    """*value*'s base harness id when it names an installed profile, else *value*."""
    found = profile(value)
    return found.base if found is not None else value


def profile_ids() -> tuple[str, ...]:
    """Every installed profile id, sorted."""
    return tuple(sorted(_table()))


def profile_env(value: object) -> dict[str, str]:
    """The env an installed profile *value* sets on its child; ``{}`` for anything else."""
    found = profile(value)
    return dict(found.env) if found is not None else {}


def _under_home(path: str, home: str, *, nt: bool) -> str | None:
    """*path* relative to *home* (``""`` for *home* itself), else ``None``; case per host."""
    mod = ntpath if nt else posixpath
    if not home or not mod.isabs(home):
        return None
    norm_path, norm_home = mod.normcase(mod.normpath(path)), mod.normcase(mod.normpath(home))
    try:
        if mod.commonpath([norm_path, norm_home]) != norm_home:
            return None
    except ValueError:  # different drives on Windows
        return None
    rest = mod.normpath(path)[len(mod.normpath(home)) :]
    return rest.lstrip(mod.sep)


def _sign_in_line(name: str, path: str, program: str, *, nt: bool, home: str) -> str:
    """The command that runs *program* with *name* set to *path*, for the host's shell.

    A path under *home* is spelled from ``$HOME``, so the copied line names no home
    path and still expands; any other path is quoted literally.
    """
    rest = _under_home(path, home, nt=nt)
    if nt:
        if rest is None:
            quoted = "'" + path.replace("'", "''") + "'"
        else:
            escaped = re.sub(r'([`"$])', r"`\1", rest)
            quoted = f'"$HOME\\{escaped}"' if escaped else '"$HOME"'
        return f"$env:{name}={quoted}; {program}"
    if rest is None:
        quoted = shlex.quote(path)
    else:
        escaped = re.sub(r'([\\"$`])', r"\\\1", rest)
        quoted = f'"$HOME/{escaped}"' if escaped else '"$HOME"'
    return f"{name}={quoted} {program}"


def sign_in_command(profile_id: object) -> str | None:
    """The sign-in command for installed profile *profile_id*, for this host's shell.

    Built from the directory the profile was installed with (resolved at the first
    config load), so it names the directory this gateway's sessions use; ``None``
    for an id that is not installed. No filesystem call.
    """
    found = profile(profile_id)
    if found is None:
        return None
    program = _SIGN_IN_PROGRAMS.get(found.base)
    located = _sign_in_location(found)
    if program is None or located is None:
        return None
    name, path, home, nt = located
    return _sign_in_line(name, path, program, nt=nt, home=home)


def _sign_in_location(found: HarnessProfile) -> tuple[str, str, str, bool] | None:
    """The env name, directory, home and host flavour *found* signs in with."""
    names = PROFILE_ENV_ALLOWLIST.get(found.base, ())
    if not names or not found.env.get(names[0]):
        return None
    nt = os.name == "nt"
    path = found.env[names[0]]
    home = os.path.expanduser("~")
    # The directory was resolved at install, so a home behind a link (``/home/u``
    # naming ``/local/home/u``) only matches in its resolved spelling.
    if _under_home(path, home, nt=nt) is None and found.resolved_home:
        home = found.resolved_home
    return names[0], path, home, nt


def sign_in_dir(profile_id: object) -> str | None:
    """The directory installed profile *profile_id* signs in from, for display.

    Spelled from ``~`` when it lies under the home directory (``~/.claude-work``),
    else the resolved absolute path; ``None`` for an id that is not installed. No
    filesystem call.
    """
    found = profile(profile_id)
    located = _sign_in_location(found) if found is not None else None
    if located is None:
        return None
    _, path, home, nt = located
    return _display_dir(path, nt=nt, home=home)


def _display_dir(path: str, *, nt: bool, home: str) -> str:
    """*path* spelled from ``~`` when it lies under *home*, else unchanged."""
    rest = _under_home(path, home, nt=nt)
    if rest is None:
        return path
    if not rest:
        return "~"
    return ("~\\" if nt else "~/") + rest


def sign_in_commands() -> dict[str, str]:
    """:func:`sign_in_command` for every installed profile that has one."""
    out: dict[str, str] = {}
    for profile_id in profile_ids():
        command = sign_in_command(profile_id)
        if command is not None:
            out[profile_id] = command
    return out


def sign_in_dirs() -> dict[str, str]:
    """:func:`sign_in_dir` for every installed profile that has one."""
    out: dict[str, str] = {}
    for profile_id in profile_ids():
        directory = sign_in_dir(profile_id)
        if directory is not None:
            out[profile_id] = directory
    return out


def _noted_attr(key: str) -> str:
    return f"_harness_choice_{key}"


def note_choice(agent: object, key: str, stored: object) -> None:
    """Keep the raw stored *key* on a loaded agent section, beside its resolved value.

    A plain attribute, not a dataclass field, so ``to_dict()``, the schema and
    ``save()`` never see a second setting.
    """
    setattr(agent, _noted_attr(key), stored if isinstance(stored, str) else "")


def noted_choice(agent: object, key: str) -> str:
    """The raw value :func:`note_choice` kept for *key*; ``""`` when none was noted."""
    value = getattr(agent, _noted_attr(key), "")
    return value if isinstance(value, str) else ""


def _roots_of(profiles: Mapping[str, HarnessProfile]) -> list[tuple[str, str]]:
    return [(name, path) for p in profiles.values() for name, path in p.env.items()]


def _lexical_roots(raw: object) -> list[tuple[str, str]]:
    """``(variable, directory)`` for every well-formed entry of *raw*, unresolved.

    The fence's live read: no filesystem call, so the gate can make it on the event
    loop; the resolver child resolves each root with the rest
    (``security.paths_targets._resolve_root_anchors``). Only an entry's shape is
    checked, so an entry the loader would drop for its directory is still fenced.
    """
    if not isinstance(raw, Mapping):
        return []
    roots: list[tuple[str, str]] = []
    for profile_id, entry in raw.items():
        try:
            _base, paths = _lexical_entry(profile_id, entry)
        except ValueError:
            continue
        roots += paths.items()
    return roots


#: :func:`_live_roots`'s last read of the configuration files where no watcher runs:
#: each file's ``(path, mtime_ns, size)`` and the roots they named. The gate asks per
#: path, so a read is reused until either file changes.
_file_roots: tuple[tuple[tuple[str, int, int], ...], list[tuple[str, str]]] | None = None
#: The last snapshot table parsed and its roots, reused while the watcher holds the
#: same object (a reload builds a new one).
_snapshot_roots: tuple[object, list[tuple[str, str]]] | None = None


def _live_roots() -> list[tuple[str, str]]:
    """The profile roots the live configuration holds, else the configuration files'."""
    global _file_roots, _snapshot_roots
    from kiro_crew.config import live

    cfg = live.snapshot()
    if cfg is not None:
        raw = getattr(getattr(cfg, "agent", None), "harness_profiles", None)
        held = _snapshot_roots
        if held is not None and held[0] is raw:
            return held[1]
        roots = _lexical_roots(raw)
        _snapshot_roots = (raw, roots)
        return roots
    from kiro_crew.config.loader_locations import read_merged_config_files
    from kiro_crew.config.paths import peek_data_home

    # Peeked, not resolved: the gate floor reads this, and must never create the data home.
    home = peek_data_home()
    paths = (home / "config.json", home / "config.local.json")
    cached = _file_roots
    stats: list[tuple[str, int, int]] = []
    for path in paths:
        try:
            info = os.stat(path)
        except FileNotFoundError:
            stats.append((str(path), -1, -1))
        except OSError:
            return cached[1] if cached is not None else []
        else:
            stats.append((str(path), info.st_mtime_ns, info.st_size))
    key = tuple(stats)
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        data = read_merged_config_files(*paths, strict=True)
    except (OSError, ValueError, RecursionError):
        # A file mid-edit or malformed keeps the last fence read: only a config that
        # reads cleanly can lift it.
        logger.debug("harness profiles: config unreadable; keeping the last fence")
        return cached[1] if cached is not None else []
    agent: Any = data.get("agent") if isinstance(data, dict) else None
    raw = agent.get("harness_profiles") if isinstance(agent, dict) else None
    roots = _lexical_roots(raw)
    _file_roots = (key, roots)
    return roots


def fenced_profile_roots() -> tuple[tuple[str, str], ...]:
    """``(variable, directory)`` for every profile directory the gate floor fences.

    The union of the installed table (resolved at install) and the live
    configuration (the watcher's snapshot, else ``config.json`` merged with
    ``config.local.json``, read unresolved by :func:`_lexical_roots`), so a profile
    added without a restart is fenced too and a lagging snapshot cannot unfence an
    installed one. No profile directory is touched here. Never raises: an
    unreadable configuration fences the installed table only.
    """
    roots = _roots_of(_table())
    try:
        roots += _live_roots()
    except Exception:  # noqa: BLE001 - the installed table is always fenced
        logger.debug("harness profiles: configuration unreadable for the fence", exc_info=True)
    return tuple(dict.fromkeys(roots))


__all__ = [
    "PROFILE_ENV_ALLOWLIST",
    "HarnessProfile",
    "base_of",
    "fenced_profile_roots",
    "install",
    "install_once",
    "note_choice",
    "noted_choice",
    "parse_harness_profiles",
    "profile",
    "profile_env",
    "profile_ids",
    "sign_in_command",
    "sign_in_commands",
    "sign_in_dir",
    "sign_in_dirs",
    "validate_harness_profiles",
]
