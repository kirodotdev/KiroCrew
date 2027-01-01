"""The registry lines of the person's ``~/.npmrc`` that a scheduled job's npm may read.

Script and command crons run on the ``cc`` tier (a granted script on ``strict``), and
both hide ``~/.npmrc`` because it can hold auth tokens (``sandbox_tiers._CC_FILES``). On
its own, npm inside a job then sees no registry and uses the public default, even on a
machine whose person points npm at their own mirror.

The gateway is not sandboxed, so it reads the file here and writes a copy that holds
only registry addresses into the run's own scratch directory, then points
``npm_config_userconfig`` at it. The real file stays hidden. npm reads the copy at the
*user* level, so a project ``.npmrc``, ``--registry`` and the job's own
``npm_config_registry`` still win, exactly as outside the sandbox. Precedence is per
key: a ``@scope:registry`` in the copy still sends that scope to its own registry when
the job passes ``--registry``; to send a scope elsewhere, pass
``--@scope:registry=<url>``.

Allowlist, never a denylist: a line reaches the copy only when its key is ``registry``
or ``@scope:registry``. A value is expanded the way npm expands it (``${VAR}`` from the
child's environment), must be an ``http(s)`` URL, and loses its user name, password,
query and fragment. On top of that:

* a plain ``registry`` is dropped when it carried a user name or password, when the
  file has an auth line for its host, or when the file sets a TLS or proxy setting
  the copy does not carry: such a mirror needs more than an address, and dropping it
  keeps the job on the public registry it uses today instead of breaking it;
* a ``@scope:registry`` is always passed: a private scope's names must never be looked
  up on the public registry, where a stranger can own them. When its host has an auth
  line the job gets a 401 there, and one log line names the scope and host; a job
  that wants the public copy passes ``--@scope:registry=https://registry.npmjs.org/``;
* any line whose URL, raw or percent-decoded, still holds an auth value from the file
  or a token-like run (20+ letters and digits mixing both) is dropped, scope too: that
  job then gets no copy of that line, as before. A ``username`` value is not such an
  auth value (a feed's user name is often a word of its own URL), though its line
  still marks the host as one that needs a sign-in;
* so is any line with a path segment that may be a key: a UUID (dashed, or 32 hex
  digits), or a segment mixing letters with more than 4 digits. A segment of digits
  alone, such as a project id, passes.

No value from the file is ever logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Mapping
from urllib.parse import unquote, urlsplit, urlunsplit

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read

logger = logging.getLogger("kiro_crew.cron_script")

#: The env key npm reads its user config path from (npm matches the prefix in any case).
USERCONFIG_ENV = "npm_config_userconfig"

#: The copy's name inside the run's scratch directory.
COPY_NAME = "npmrc-registry"

# Guards the gateway's memory against a huge file planted at ~/.npmrc; a real one is a
# few hundred bytes. Past it the job simply gets no copy (today's behaviour).
_MAX_BYTES = 1 << 20
# A key or value longer than this is skipped before any pattern runs on it, so one long
# line cannot make the gateway's regex checks slow. A real registry line is far shorter.
_MAX_FIELD = 2048

_SCOPE_KEY = re.compile(r"@[a-z0-9][a-z0-9._~-]*:registry", re.IGNORECASE)
# Keys npm treats as credentials, per registry (``//host/path/:<suffix>``) or top level.
_AUTH_SUFFIXES = ("_authtoken", "_auth", "_password", "username", "certfile", "keyfile")
_TOP_LEVEL_AUTH = frozenset({"_authtoken", "_auth", "_password", "username"})
# Settings a mirror may need that the copy does not carry (they can hold a sign-in, or
# a job on the public registry does not need them): a plain registry stays out when the
# file sets one, so the job keeps the public registry that works for it today.
_MIRROR_NEEDS = frozenset(
    {
        "ca",
        "ca[]",
        "cafile",
        "cert",
        "key",
        "strict-ssl",
        "proxy",
        "https-proxy",
        "http-proxy",
        "noproxy",
    }
)
# npm's env-replace: ``${NAME}`` or ``${NAME?}``, an odd run of backslashes escapes it.
_ENV_REF = re.compile(r"(\\*)\$\{([^${}?]+)(\?)?\}")
_SECTION = re.compile(r"\[[^\]]*\]\s*")
_LINE_BREAKS = re.compile(r"[\r\n]+")
# A run of 20+ letters and digits mixing both: how a token looks when a registry puts it
# in its URL. Repository names carry separators and do not match.
_TOKEN_LIKE = re.compile(r"(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{20,}")
# A path segment that may be a key: a UUID, dashed or as 32 hex digits with a letter
# among them (digits alone are an id and pass).
_UUID_LIKE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|(?=[0-9]*[a-f])[0-9a-f]{32}",
    re.I,
)
_ASCII_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _unsafe(value: str) -> str:
    """A key or value as npm's ``ini`` parser reads it.

    Quoted: single quotes are stripped, then the text goes through ``JSON.parse`` and is
    kept as it was when that fails. Unquoted: cut at the first unescaped ``;`` or ``#``.
    """
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        if value[0] == "'":
            value = value[1:-1]
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            return value
        # Not text (an all-digit token parses as a number): keep it as written, so an
        # auth value is still recognised as one.
        return parsed if isinstance(parsed, str) else value
    out: list[str] = []
    escaped = False
    for ch in value:
        if escaped:
            out.append(ch if ch in "\\;#" else "\\" + ch)
            escaped = False
        elif ch in ";#":
            break
        elif ch == "\\":
            escaped = True
        else:
            out.append(ch)
    if escaped:
        out.append("\\")
    return "".join(out).strip()


def _parse(text: str) -> list[tuple[str, str]]:
    """The top-level ``key = value`` pairs, in file order; a ``[section]`` ends them."""
    pairs: list[tuple[str, str]] = []
    for raw in _LINE_BREAKS.split(text):
        line = raw.strip()
        if not line or line[0] in ";#":
            continue
        if _SECTION.fullmatch(line):
            break
        key, sep, value = line.partition("=")
        if not sep or not key.strip():
            continue
        pairs.append((_unsafe(key), _unsafe(value)))
    return pairs


def _expand(text: str, env: Mapping[str, str]) -> str | None:
    """*text* with ``${VAR}`` filled from *env*, as npm does; None when one is unset."""
    missing = False

    def sub(match: re.Match[str]) -> str:
        nonlocal missing
        slashes, name, optional = match.group(1), match.group(2), match.group(3)
        if len(slashes) % 2:
            return match.group(0)[(len(slashes) + 1) // 2 :]
        found = env.get(name)
        if found is None:
            if not optional:
                missing = True
            found = ""
        return slashes[len(slashes) // 2 :] + found

    expanded = _ENV_REF.sub(sub, text)
    return None if missing else expanded


def _auth_suffix(key: str) -> bool:
    lowered = key.lower()
    return lowered in _TOP_LEVEL_AUTH or (
        lowered.startswith("//") and lowered.rpartition(":")[2] in _AUTH_SUFFIXES
    )


def _auth_hosts(pairs: list[tuple[str, str]]) -> tuple[set[tuple[str, int | None]], bool]:
    """The hosts with a per-registry auth line, and whether any auth applies to every host.

    A top-level auth key, or a per-registry one whose host cannot be read (an unset
    ``${VAR}`` in it), counts as auth for every host: the safe reading for a plain
    registry, which is then left out.
    """
    hosts: set[tuple[str, int | None]] = set()
    everywhere = False
    for key, _value in pairs:
        if not _auth_suffix(key):
            continue
        if key.lower() in _TOP_LEVEL_AUTH:
            everywhere = True
            continue
        host, port = None, None
        if "${" not in key:  # an unset variable is left in the key
            try:
                parts = urlsplit("http:" + key.rpartition(":")[0])
                host, port = parts.hostname, parts.port
            except ValueError:
                host = None
        if not host:
            everywhere = True
            continue
        # No scheme in the key: a default port on either scheme is the same host.
        hosts.add((host.lower(), None if port in (80, 443) else port))
    return hosts, everywhere


def _secrets(pairs: list[tuple[str, str]], env: Mapping[str, str]) -> list[str]:
    """Every auth value in the file, lower-cased, so no URL that embeds one is copied.

    A ``username`` value is left out: it is a name, often a word of the feed's own URL.
    """
    found = []
    for key, value in pairs:
        if not _auth_suffix(key) or key.lower().rpartition(":")[2] == "username":
            continue
        for candidate in (value, _expand(value, env)):
            if candidate and len(candidate) >= 4:
                found.append(candidate.lower())
    return found


def _looks_secret(url: str, secrets: list[str]) -> bool:
    """Whether *url*, raw or percent-decoded, holds a file secret or a token-like run."""
    for form in (url, unquote(url)):
        lowered = form.lower()
        if any(secret in lowered for secret in secrets) or _TOKEN_LIKE.search(form):
            return True
    return False


def _keylike_segment(path: str) -> bool:
    """Whether a segment of *path*, raw or percent-decoded, may be a key (see the module doc)."""
    for form in (path, unquote(path)):
        for segment in PurePosixPath(form).parts:
            if _UUID_LIKE.fullmatch(segment):
                return True
            digits = sum(ch in "0123456789" for ch in segment)
            if digits > 4 and any(ch in _ASCII_LETTERS for ch in segment):
                return True
    return False


def _short(key: str, value: str) -> bool:
    return len(key) <= _MAX_FIELD and len(value) <= _MAX_FIELD


def registry_lines(text: str, env: Mapping[str, str]) -> list[str]:
    """The ``key="value"`` lines of *text* that may reach a job's npm (see the module doc)."""
    pairs = [(_expand(k, env) or k, v) if _short(k, v) else (k, v) for k, v in _parse(text)]
    kept = [(k, v) for k, v in pairs if _short(k, v)]
    auth_hosts, auth_everywhere = _auth_hosts(kept)
    # A skipped line may be a long sign-in, so it counts as auth for every host.
    auth_everywhere = auth_everywhere or len(kept) < len(pairs)
    secrets = _secrets(kept, env)
    needs_more = any(key.lower() in _MIRROR_NEEDS for key, _value in kept)
    chosen: dict[str, str] = {}
    for key, value in pairs:  # a later duplicate replaces an earlier one, as in npm
        plain = key == "registry"
        if not plain and not _SCOPE_KEY.fullmatch(key):
            continue
        chosen.pop(key, None)
        if not _short(key, value):
            continue
        expanded = _expand(value, env)
        # npm expands the copy again, so an escaped ``\${VAR}`` left in it would turn into
        # the variable's value in the child: a URL still holding ``${`` is dropped. A job's
        # env can make the value long, so the bound is checked again after expansion.
        if expanded is None or "${" in expanded or len(expanded) > _MAX_FIELD:
            continue
        if any(ch.isspace() or ord(ch) < 0x20 for ch in expanded):
            continue
        try:
            parts = urlsplit(expanded)
            port = parts.port
        except ValueError:
            continue
        scheme = parts.scheme.lower()
        if scheme not in _DEFAULT_PORTS or not parts.hostname or "\\" in expanded:
            continue
        host, port = _host_key(parts.hostname, port, scheme)
        if plain and (
            "@" in parts.netloc or auth_everywhere or needs_more or (host, port) in auth_hosts
        ):
            continue
        shown_host = f"[{host}]" if ":" in host else host
        netloc = shown_host if port is None else f"{shown_host}:{port}"
        url = urlunsplit((scheme, netloc, parts.path or "/", "", ""))
        if _looks_secret(url, secrets) or _keylike_segment(parts.path):
            continue
        if not plain and (auth_everywhere or (host, port) in auth_hosts):
            # Passed anyway: a private scope looked up on the public registry could get
            # a stranger's package. The job gets a 401 from this host instead.
            logger.info(
                "cron npm registry: %s goes to %s without its sign-in", key.split(":")[0], netloc
            )
        chosen[key] = url
    return [f"{key}={json.dumps(url)}" for key, url in chosen.items()]


def _host_key(host: str, port: int | None, scheme: str) -> tuple[str, int | None]:
    return host.lower(), None if port == _DEFAULT_PORTS.get(scheme) else port


def _read_npmrc(path: Path) -> str | None:
    """The file's text, or None. Only a regular file is read: a FIFO would block."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.debug("cron npm registry: could not read the user npmrc (%s)", type(exc).__name__)
        return None
    fh = None
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            fh = os.fdopen(fd, "rb")
    except OSError as exc:
        logger.debug("cron npm registry: could not read the user npmrc (%s)", type(exc).__name__)
    finally:
        if fh is None:  # the file object did not take the descriptor over
            with contextlib.suppress(OSError):
                os.close(fd)
    if fh is None:
        return None
    try:
        with fh:
            data = bounded_read(fh, _MAX_BYTES + 1)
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
        data = ("\n".join(lines) + "\n").encode("utf-8")
        fd = os.open(copy, flags, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except (OSError, ValueError) as exc:
        logger.debug("cron npm registry: could not write the copy (%s)", type(exc).__name__)
        return {}
    return {USERCONFIG_ENV: str(copy)}
