"""The registry lines of the person's ``~/.npmrc`` that a scheduled job's npm may read.

Script and command crons run on the ``cc`` tier (a granted script on ``strict``), and
both hide ``~/.npmrc`` because it can hold auth tokens (``sandbox_tiers._CC_FILES``). On
its own, npm inside a job then sees no registry and uses the public default, even on a
machine whose person points npm at their own mirror.

The gateway is not sandboxed, so it reads the file here and writes a copy that holds
only registry addresses into the run's own scratch directory, then points
``npm_config_userconfig`` at it. The real file stays hidden. npm reads the copy at the
*user* level, so a project ``.npmrc``, ``--registry`` and the job's own
``npm_config_registry`` still win, exactly as outside the sandbox.

Allowlist, never a denylist: a line reaches the copy only when its key is ``registry``
or ``@scope:registry``. A value is expanded the way npm expands it (``${VAR}`` from the
child's environment), must be an ``http(s)`` URL, and loses its user name, password,
query and fragment. On top of that:

* a plain ``registry`` is dropped when it carried a user name or password, or when the
  file has an auth line for its host: such a mirror needs a sign-in the job cannot
  have, and dropping it keeps the job on the public registry it uses today instead of
  breaking it with a 401;
* a ``@scope:registry`` is always passed: a private scope's names must never be looked
  up on the public registry, and a 401 from the right place is the clearer failure;
* any line whose URL still contains a secret value from the file is dropped.

No value from the file is ever logged.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit, urlunsplit

from kiro_crew import platform_compat

logger = logging.getLogger("kiro_crew.cron_script")

#: The env key npm reads its user config path from (npm matches the prefix in any case).
USERCONFIG_ENV = "npm_config_userconfig"

#: The copy's name inside the run's scratch directory.
COPY_NAME = "npmrc-registry"

# Guards the gateway's memory against a huge file planted at ~/.npmrc; a real one is a
# few hundred bytes. Past it the job simply gets no copy (today's behaviour).
_MAX_BYTES = 1 << 20

_SCOPE_KEY = re.compile(r"@[a-z0-9][a-z0-9._~-]*:registry", re.IGNORECASE)
# Keys npm treats as credentials, per registry (``//host/path/:<suffix>``) or top level.
_AUTH_SUFFIXES = ("_authtoken", "_auth", "_password", "username", "certfile", "keyfile")
_TOP_LEVEL_AUTH = frozenset({"_authtoken", "_auth", "_password", "username"})
_ENV_REF = re.compile(r"(?<!\\)\$\{([^}]*)\}")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _unquote(value: str) -> str:
    """A value as npm's ``ini`` parser reads it: quotes removed, else cut at ``;``/``#``."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    out: list[str] = []
    escaped = False
    for ch in value:
        if escaped:
            out.append(ch if ch in "\\;#" else "\\" + ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch in ";#":
            break
        else:
            out.append(ch)
    if escaped:
        out.append("\\")
    return "".join(out).strip()


def _parse(text: str) -> list[tuple[str, str]]:
    """The top-level ``key = value`` pairs, in file order; a ``[section]`` ends them."""
    pairs: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in ";#":
            continue
        if line.startswith("["):
            break
        key, sep, value = line.partition("=")
        if sep:
            pairs.append((_unquote(key), _unquote(value)))
    return pairs


def _expand(value: str, env: Mapping[str, str]) -> str | None:
    """``${VAR}`` filled from *env*, as npm does; None when a variable is unset."""
    missing = False

    def sub(match: re.Match[str]) -> str:
        nonlocal missing
        found = env.get(match.group(1))
        if found is None:
            missing = True
            return ""
        return found

    expanded = _ENV_REF.sub(sub, value)
    return None if missing else expanded


def _host_key(host: str, port: int | None, scheme: str) -> tuple[str, int | None]:
    return host.lower(), None if port == _DEFAULT_PORTS.get(scheme) else port


def _auth_hosts(pairs: list[tuple[str, str]]) -> tuple[set[tuple[str, int | None]], bool]:
    """The hosts that have a per-registry auth line, and whether a top-level one exists."""
    hosts: set[tuple[str, int | None]] = set()
    top_level = False
    for key, _value in pairs:
        lowered = key.lower()
        if lowered in _TOP_LEVEL_AUTH:
            top_level = True
            continue
        if not lowered.startswith("//"):
            continue
        prefix, _, suffix = lowered.rpartition(":")
        if suffix not in _AUTH_SUFFIXES:
            continue
        try:
            parts = urlsplit("http:" + prefix)
            port = parts.port
        except ValueError:
            continue
        if parts.hostname:
            # No scheme in the key: a default port on either scheme is the same host.
            hosts.add((parts.hostname.lower(), None if port in (80, 443) else port))
    return hosts, top_level


def _secrets(pairs: list[tuple[str, str]]) -> list[str]:
    """Every auth value in the file, so no URL that embeds one is ever copied."""
    found = []
    for key, value in pairs:
        lowered = key.lower()
        is_auth = lowered in _TOP_LEVEL_AUTH or (
            lowered.startswith("//") and lowered.rpartition(":")[2] in _AUTH_SUFFIXES
        )
        if is_auth and len(value) >= 4:
            found.append(value)
    return found


def registry_lines(text: str, env: Mapping[str, str]) -> list[str]:
    """The ``key=value`` lines of *text* that may reach a job's npm (see the module doc)."""
    pairs = _parse(text)
    auth_hosts, top_level_auth = _auth_hosts(pairs)
    secrets = _secrets(pairs)
    chosen: dict[str, str] = {}
    for key, value in pairs:  # a later duplicate replaces an earlier one, as in npm
        plain = key == "registry"
        if not plain and not _SCOPE_KEY.fullmatch(key):
            continue
        chosen.pop(key, None)
        expanded = _expand(value, env)
        if expanded is None or any(ch.isspace() or ord(ch) < 0x20 for ch in expanded):
            continue
        try:
            parts = urlsplit(expanded)
            port = parts.port
        except ValueError:
            continue
        scheme = parts.scheme.lower()
        if scheme not in _DEFAULT_PORTS or not parts.hostname:
            continue
        host, port = _host_key(parts.hostname, port, scheme)
        if plain and ("@" in parts.netloc or top_level_auth or (host, port) in auth_hosts):
            continue
        shown_host = f"[{host}]" if ":" in host else host
        netloc = shown_host if port is None else f"{shown_host}:{port}"
        url = urlunsplit((scheme, netloc, parts.path or "/", "", ""))
        if any(secret in url for secret in secrets):
            continue
        chosen[key] = url
    return [f"{key}={url}" for key, url in chosen.items()]


def _read_npmrc(path: Path) -> str | None:
    try:
        with open(path, "rb") as fh:
            data = fh.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.debug("cron npm registry: could not read the user npmrc (%s)", type(exc).__name__)
        return None
    if len(data) > _MAX_BYTES:
        logger.debug("cron npm registry: the user npmrc is over %d bytes; not copied", _MAX_BYTES)
        return None
    return data.decode("utf-8", errors="replace")


def npm_registry_env(scratch: Path, env: Mapping[str, str]) -> dict[str, str]:
    """``{npm_config_userconfig: <copy>}`` for a job whose sandbox hides ``~/.npmrc``.

    *scratch* is the run's own private directory (the copy goes with it); *env* is the
    child's environment, used for ``${VAR}`` and to leave a user config the person
    already chose alone. Returns ``{}`` when there is nothing to pass. Never raises.
    """
    if platform_compat.IS_WINDOWS:
        # The Windows launcher does not hide ~/.npmrc, so the job reads it itself, and a
        # copy without its tokens would only take them away.
        return {}
    if any(key.lower() == USERCONFIG_ENV for key in env):
        return {}
    text = _read_npmrc(Path.home() / ".npmrc")
    if not text:
        return {}
    lines = registry_lines(text, env)
    if not lines:
        return {}
    copy = scratch / COPY_NAME
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(copy, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError as exc:
        logger.debug("cron npm registry: could not write the copy (%s)", type(exc).__name__)
        return {}
    return {USERCONFIG_ENV: str(copy)}
