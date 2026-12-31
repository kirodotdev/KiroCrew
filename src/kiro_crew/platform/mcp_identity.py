"""What an MCP server IS to governance: its address, its package or its command.

The ``mcp`` scope matches a server by the name a person gave it, so a rename steps
around it. The ``mcp_servers`` scope matches the identity minted here instead, which
is read from the entry that starts the server and never from its name:

* a remote server is its address, ``https://mcp.example.com/mcp`` (no query, no
  fragment, no userinfo);
* a server a package runner starts is its package, ``npm:@playwright/mcp@1.2.3``,
  ``pypi:mcp-server-fetch`` or ``oci:ghcr.io/acme/tickets@2``;
* any other local server is its command line, ``command:/opt/acme/bin/server --stdio``.

A runner call is read as a package only when it is plain (:func:`_npm_package` and its
siblings) and the caller vouches that the program IS this computer's runner
(*trusted_runner*): a program elsewhere that is only called ``npx`` is a ``command:``
identity. So is a call that adds a second package, names a git or file source, or points
the runner at another registry, so an allow list that names a package never admits one by
accident.

An entry with both a ``url`` and a ``command`` and no remote ``type`` is read as remote by
some clients and as local by others, so it has two identities and governance judges both.

:func:`match_mcp_server` is the ``mcp_server`` match strategy
(``matching._MATCHERS``). Pure string work: no file, no network. Argument matching
reads which host it runs on (``_WINDOWS_HOST``).
"""

from __future__ import annotations

import fnmatch
import ntpath
import posixpath
import re
import shlex
import sys
from typing import Any, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

COMMAND_PREFIX = "command:"
_PACKAGE_KINDS = ("npm", "pypi", "oci")
#: The ``type`` values that make an entry remote whatever else it holds
#: (``mcp_cleanup.MCP_REMOTE_TRANSPORT_TYPES``, pinned equal by a test).
_REMOTE_TYPES = ("http", "sse")
_RUNNERS = frozenset({"npx", "bunx", "uvx", "pipx", "docker", "podman"})

_NPM_SPEC = re.compile(
    r"(?P<name>(?:@[A-Za-z0-9~-][\w.~-]*/)?[A-Za-z0-9~-][\w.~-]*)(?:@(?P<version>[\w.+~^*-]+))?",
    re.ASCII,
)
_PYPI_SPEC = re.compile(
    r"(?P<name>[A-Za-z0-9][\w.-]*)(?:\[[\w.,-]*\])?(?:(?:==|@)(?P<version>[\w.+!*-]+))?", re.ASCII
)
_OCI_SPEC = re.compile(
    r"(?P<name>[A-Za-z0-9][\w.:/-]*?)(?::(?P<tag>[\w.-]+))?(?:@(?P<digest>sha256:[0-9a-fA-F]+))?",
    re.ASCII,
)

#: Runner options that do not change WHICH package runs. Any other option before the
#: package makes the call a ``command:`` identity.
_NPM_FLAGS = frozenset({"-y", "--yes", "-q", "--quiet", "--prefer-offline", "--prefer-online"})
_PYPI_FLAGS = frozenset({"-q", "--quiet", "--refresh", "--isolated", "--no-cache", "--native-tls"})
_PYPI_VALUE_FLAGS = frozenset({"-p", "--python"})
_OCI_FLAGS = frozenset(
    {"-i", "--interactive", "-t", "--tty", "-it", "-ti", "--rm", "--init", "--read-only"}
)
_OCI_VALUE_FLAGS = frozenset(
    {
        *("-e", "--env", "--env-file", "--name", "-v", "--volume", "--mount", "-p", "--publish"),
        *("--network", "--net", "-w", "--workdir", "-u", "--user", "--platform", "--pull"),
        *("--add-host", "-l", "--label", "-m", "--memory", "--cpus"),
    }
)

#: Environment names (case-folded prefixes) that can point a runner at another source.
_SOURCE_ENV = {
    "npm": ("npm_config_", "bun_config_"),
    "pypi": ("uv_", "pip_", "pipx_"),
    "oci": ("docker_", "container_"),
}


def program_name(command: str) -> str:
    """The file name of *command* without its directory or a Windows launcher suffix."""
    return _without_launcher(ntpath.basename(command))


def _without_launcher(program: str) -> str:
    stem, ext = ntpath.splitext(program)
    return stem if ext.casefold() in (".exe", ".cmd", ".bat") else program


def _after_options(
    args: Sequence[str], flags: frozenset, value_flags: frozenset = frozenset()
) -> str:
    """The first positional of *args*, or ``""`` when an option not listed precedes it."""
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif not arg.startswith("-"):
            return arg
        elif arg in value_flags:
            skip = True
        elif arg not in flags and arg.split("=", 1)[0] not in value_flags:
            return ""
    return ""


def _npm_package(spec: str) -> str:
    found = _NPM_SPEC.fullmatch(spec)
    return _package("npm", found["name"], found["version"]) if found else ""


def _pypi_package(spec: str) -> str:
    found = _PYPI_SPEC.fullmatch(spec)
    return _package("pypi", found["name"], found["version"]) if found else ""


def _oci_package(spec: str) -> str:
    found = _OCI_SPEC.fullmatch(spec)
    return _package("oci", found["name"], found["digest"] or found["tag"]) if found else ""


def _package(kind: str, name: str, version: Optional[str]) -> str:
    return f"{kind}:{_package_name(kind, name)}" + (f"@{version}" if version else "")


def _package_name(kind: str, name: str) -> str:
    """*name* in the one spelling its registry treats as equal; ``*`` and ``?`` survive."""
    name = name.casefold()
    if kind == "pypi":
        return re.sub(r"[-_.]+", "-", name)
    if kind == "oci":
        first, slash, _rest = name.partition("/")
        if "*" in first or "?" in first:
            return name
        if not slash:
            return f"docker.io/library/{name}"
        if "." not in first and ":" not in first and first != "localhost":
            return f"docker.io/{name}"
    return name


def _runner_package(command: str, args: Sequence[str]) -> str:
    """The package a plain runner call starts, or ``""``."""
    runner = program_name(command).casefold()
    if runner in ("npx", "bunx"):
        return _npm_package(_after_options(args, _NPM_FLAGS))
    if runner == "uvx":
        return _pypi_package(_after_options(args, _PYPI_FLAGS, _PYPI_VALUE_FLAGS))
    if runner == "pipx" and args[:1] == ["run"]:
        return _pypi_package(_after_options(args[1:], frozenset()))
    if runner in ("docker", "podman") and args[:1] == ["run"]:
        return _oci_package(_after_options(args[1:], _OCI_FLAGS, _OCI_VALUE_FLAGS))
    return ""


def _plain_path(path: str) -> str:
    """*path* with its ``.`` and ``..`` steps taken, as every client takes them."""
    kept: List[str] = []
    steps = path.split(posixpath.sep)[1:]
    for i, step in enumerate(steps):
        plain = step.lower().replace("%2e", ".")
        if plain == "..":
            del kept[-1:]
        elif plain != ".":
            kept.append(step)
        if plain in (".", "..") and i == len(steps) - 1:
            kept.append("")
    return "/" + "/".join(kept) if steps else ""


def _url_identity(url: str) -> str:
    """*url* as ``scheme://host[:port]/path``, or the raw text when it has no plain host.

    A host that still holds a placeholder (``https://${HOST}/mcp``) names no server
    yet, and clients disagree about where the host of an address with a backslash ends,
    so both keep a spelling no address pattern matches.
    """
    unreadable = f"url:{url.strip()}"
    try:
        parts = urlsplit(url.strip())
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return unreadable
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host or re.search(r"[\s${}%*?]", host):
        return unreadable
    if "\\" in url:
        return unreadable
    host = f"[{host}]" if ":" in host else host
    if port is not None and (scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    path = _plain_path(parts.path)
    return f"{scheme}://{host}{path if path != '/' else ''}"


def is_package_runner(command: str) -> bool:
    """Whether *command* is called what a package runner is called."""
    return program_name(command).casefold() in _RUNNERS


def mcp_server_identities(
    entry: Mapping[str, Any], *, trusted_runner: bool = True
) -> Tuple[str, ...]:
    """The identities of the server *entry* starts; none when it starts nothing.

    One, except for an entry clients disagree about (the module docstring).
    """
    url, command = entry.get("url"), entry.get("command")
    found: List[str] = []
    if isinstance(url, str) and url.strip():
        found.append(_url_identity(url))
        if entry.get("type") in _REMOTE_TYPES:
            return tuple(found)
    if isinstance(command, str) and command.strip():
        found.append(_command_identity(entry, command.strip(), trusted_runner))
    return tuple(found)


def _command_identity(entry: Mapping[str, Any], command: str, trusted_runner: bool) -> str:
    raw = entry.get("args")
    args = [str(a) for a in raw] if isinstance(raw, (list, tuple)) else []
    package = _runner_package(command, args) if trusted_runner else ""
    if package:
        env = entry.get("env")
        names = [str(n).casefold() for n in env] if isinstance(env, Mapping) else []
        if not any(n.startswith(_SOURCE_ENV[package.split(":", 1)[0]]) for n in names):
            return package
    program = command.replace("\\", "/")
    if ".." in program.split(posixpath.sep):
        program = posixpath.normpath(program)
    return COMMAND_PREFIX + shlex.join([program, *args])


def _split_package(text: str) -> Tuple[str, str, str]:
    """``(kind, name, version)`` of a package identity or pattern; ``("", "", "")`` if not one."""
    kind, colon, rest = text.partition(":")
    kind = kind.strip().casefold()
    if not colon or kind not in _PACKAGE_KINDS:
        return "", "", ""
    at = rest.find("@", 1)
    name, version = (rest, "") if at < 0 else (rest[:at], rest[at + 1 :])
    if kind == "oci" and at < 0:
        # ``image:tag`` as docker writes it. A colon before the last ``/`` is a port.
        head, colon, tag = name.rpartition(":")
        if colon and "/" not in tag:
            name, version = head, tag
    return kind, _package_name(kind, name.strip()), version.strip()


#: Whether the servers this host starts run on Windows, where ``\\`` separates a path.
_WINDOWS_HOST = sys.platform == "win32"


def _match_command_line(item: str, pattern: str) -> bool:
    try:
        words = shlex.split(item)
        wanted: List[str] = shlex.split(pattern.replace("\\", "/"))
    except ValueError:
        return False
    if not words or not wanted:
        return False
    program = words[0] if "/" in wanted[0] else ntpath.basename(words[0])
    spellings, rule = [program, _without_launcher(program)], wanted[0]
    args = words[1:]
    paths: Sequence[str] = args
    if spellings[0] != spellings[1] or re.match("[A-Za-z]:/", words[0]):
        # A Windows program: its file names have no case, and a rule may leave the suffix out.
        spellings, rule = [s.casefold() for s in spellings], rule.casefold()
        if _WINDOWS_HOST:
            # On Windows its path operands are also read with ``\`` as ``/``, as the rule
            # already is, so ``C:\data`` in the entry and ``C:\data`` or ``C:/data`` in
            # the rule are one spelling (:func:`_windows_path_spelling`). The argument
            # as written still counts, so no rule matches less.
            paths = [_windows_path_spelling(a) for a in args]
    if not any(fnmatch.fnmatchcase(s, rule) for s in spellings):
        return False
    return len(wanted) == 1 or _match_args(args, wanted[1:], paths)


def _windows_path_spelling(arg: str) -> str:
    """*arg* with ``\\`` read as ``/`` when it is a Windows path operand, else as is.

    A path operand is a drive path (``C:\\data``) or one relative to the folder
    (``.\\x``, ``..\\x``), alone or as an option's value (``--root=C:\\data``). Any
    other argument (a separator, a pattern, a URL, a path handed on to another
    system) keeps its ``\\``: an exact rule then names only the value written.
    """
    head, eq, value = arg.partition("=") if arg.startswith("-") else ("", "", arg)
    drive = value[:1].isascii() and value[:1].isalpha() and value[1:2] == ":"
    if (drive and value[2:3] in ("\\", "/")) or value.startswith((".\\", "..\\")):
        return head + eq + value.replace("\\", "/")
    return arg


def _match_args(
    args: Sequence[str], wanted: Sequence[str], paths: Optional[Sequence[str]] = None
) -> bool:
    """Whether each argument matches its own pattern; a bare ``*`` takes any number of them.

    Argument by argument, so words split another way are another command. *paths*,
    the same arguments in their Windows path spelling, also match, one at a time.
    """
    paths = args if paths is None else paths
    reach = {0}
    for pattern in wanted:
        if pattern == "*":
            reach = set(range(min(reach), len(args) + 1))
        else:
            reach = {
                i + 1
                for i in reach
                if i < len(args)
                and (
                    fnmatch.fnmatchcase(args[i], pattern) or fnmatch.fnmatchcase(paths[i], pattern)
                )
            }
        if not reach:
            return False
    return len(args) in reach


def _match_url(item: str, pattern: str) -> bool:
    """Scheme and host first, then the path, so a ``*`` in one never reaches the other."""
    it = re.fullmatch(r"(https?)://([^/]+)(/.*)?", item)
    pat = re.fullmatch(r"(https?)://([^/]+)(/.*)?", pattern, re.IGNORECASE)
    if it is None or pat is None or it[1] != pat[1].lower():
        return False
    # ``[`` is an IPv6 bracket here, never a character class.
    host = pat[2].casefold().replace("[", "[[]")
    if not fnmatch.fnmatchcase(it[2].casefold(), host):
        return False
    path = pat[3] or ""
    return path in ("", "/") or fnmatch.fnmatchcase(it[3] or "/", path)


def match_mcp_server(item: str, pattern: str) -> bool:
    """Whether the server identity *item* is one *pattern* names.

    * ``*`` names every server.
    * ``https://mcp.example.com`` names every path on that address, and
      ``https://*.example.com/mcp`` one path on every subdomain. A ``*`` in the host
      stops at the first ``/``.
    * ``npm:@acme/*``, ``pypi:mcp-server-fetch`` and ``oci:ghcr.io/acme/*`` name every
      version; ``npm:@acme/tickets@1.*`` only those. An entry that pins no version
      matches a versioned pattern only when the pattern is ``@*``.
    * ``command:server`` names a program in any folder, ``command:/opt/acme/bin/*`` a
      program by path. Words after the program are matched against its arguments one by
      one, and a ``*`` on its own takes any number of them. A Windows program matches with
      or without its ``.exe``, in any case.
    """
    item, pattern = item.strip(), pattern.strip()
    if pattern == "*":
        return True
    if item.startswith(COMMAND_PREFIX):
        head, body = pattern[: len(COMMAND_PREFIX)], pattern[len(COMMAND_PREFIX) :]
        return head.casefold() == COMMAND_PREFIX and _match_command_line(
            item[len(COMMAND_PREFIX) :], body
        )
    kind, name, version = _split_package(item)
    if kind:
        p_kind, p_name, p_version = _split_package(pattern)
        return (
            kind == p_kind
            and fnmatch.fnmatchcase(name, p_name)
            and (not p_version or fnmatch.fnmatchcase(version, p_version))
        )
    return _match_url(item, pattern)
