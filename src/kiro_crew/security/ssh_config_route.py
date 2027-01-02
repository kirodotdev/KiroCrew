"""Prove four ssh config routes for a dotted target with no DNS record.

Only a HostName rewrite without a proxy, one ProxyJump without ProxyCommand,
exactly ``ssh [-q] -W %h:%p host`` (either option order), or a plain
ProxyCommand with no options except ``-`` that dials ``%h``, ``%h:%p`` or
``tcp:%h:%p``/``tcp4:%h:%p``/``tcp6:%h:%p`` (case-insensitive prefix) qualifies. Every
hop address must pass the live IP-host guard; a plain ProxyCommand has no hop
to check, so its final HostName must be a dotted name or an IP literal and no
other word may spell an address or name this machine. Host patterns treat only ``*``
and ``?`` as wildcards, as in OpenSSH. A matching Host or Match block
that sets a destination key, other proxies, extra flags, hop chains and
nonliteral hop destinations refuse, except that an ``ssh -W`` hop whose own route
is one plain ProxyCommand (no ProxyJump, a literal network HostName) is proven the
same way a final host behind a plain ProxyCommand is; in a hop's block an exact ``ProxyCommand none``
is a direct connection and does not count. Proxy forms require a literal final HostName
and check its IP literal or locally resolved addresses, without checking its Host
block; a literal name with no local DNS answer is left for the proxy to resolve.
A route-cleared name has the same standing as a DNS-cleared name: outer
``-F``/``-S``/``rsync -e`` routing remains the documented network-fence residual.
Config bytes and Includes are read at the configured sandbox tier (unconfined when
that tier is off) into a snapshot fed to ssh -G on stdin.
NUL, lone CR and whitespace other than space, tab and newline refuse before
parsing; CRLF line endings are accepted.
The proof runs ssh, sh and head from trusted system directories, never through PATH.
An Include inside a block is inlined there, and its file may not open a block
of its own. On native Windows, which has no sandbox backend, nothing is read or run
unless ``agent.sandbox_allow_unsandboxed_exec`` is on; then Kiro Crew's own Python
reads the files, only from a local drive, and ssh -G gets the snapshot as a
temporary file. There the answer counts only for a command that runs that same ssh
client (``destination_for_the_proven_client``), and a config refuses when it makes ssh -G look up
a path or an account, or when ssh would read an Include from another folder than the
proof does. Unreadable files, unsafe Match criteria, a sandbox tier no backend can
confine, and missing trusted executables refuse. Runs off-loop; failures cannot retain
a route-only allow.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.sandbox_launcher_program import _ssh_config_words

# How long ``ssh -G`` and each sandboxed config read may take, and how many
# nested Include levels are read (OpenSSH's own nesting limit is 16).
_SSH_G_TIMEOUT_SECS = 5.0
_INCLUDE_DEPTH_MAX = 16
# A config file larger than this is not read, so the route is not proven; the
# snapshot of every file read together has its own cap.
_CONFIG_BYTES_MAX = 1 << 20
_SNAPSHOT_BYTES_MAX = 4 << 20
# Resets ssh to the top-level state, as the end of an included file does.
_MATCH_ALL = "Match all"
_ROUTE_KEYS = ("hostname", "proxyjump", "proxycommand")
# Keys that can change where a section's host connects: a section that sets
# none of them (SendEnv, User, Port, ...) leaves the destination alone.
_DESTINATION_KEYS = _ROUTE_KEYS + (
    "canonicalizehostname",
    "canonicaldomains",
    "canonicalizefallbacklocal",
    "canonicalizemaxdots",
    "canonicalizepermittedcnames",
)

# The two programs run inside the agent's sandbox to read config.  Each takes
# its path or glob as a positional argument, never inside the script text.
# Prints the first $2 bytes of $1 with the trusted head at $3; exits 97 if absent.
_READ_SCRIPT = 'if [ -e "$1" ]; then exec "$3" -c "$2" -- "$1"; fi; exit 97'
_READ_MISSING = 97
# Prints every existing path the glob $1 expands to, each ending in NUL.  IFS
# is empty, so the unquoted $1 is expanded as a glob but never split.
_GLOB_SCRIPT = 'IFS=; for f in $1; do if [ -e "$f" ]; then printf "%s\\0" "$f"; fi; done'
_GLOB_CHARS = "*?["
# The same two programs for Windows, which has no sh or head.
_WINDOWS_READ_SCRIPT = """import os, sys
path, limit = sys.argv[1:]
if not os.path.exists(path):
    sys.exit(97)
if not os.path.isfile(path):
    sys.exit(1)
with open(path, "rb") as fh:
    sys.stdout.buffer.write(fh.read(int(limit)))
"""
_WINDOWS_GLOB_SCRIPT = """import glob, sys
for name in glob.glob(sys.argv[1]):
    sys.stdout.buffer.write(name.encode("utf-8") + b"\\0")
"""
# A Windows path on a drive letter, so never a share, a device or a stream.
_WINDOWS_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^:]*")
# A config word that names a share, or the home folder of another account: looking
# either one up can contact another machine.
_WINDOWS_REMOTE_WORD_RE = re.compile(r"(?:^|[\s=,])(?:[\\/]{2}|~[^\\/\s])")
# A config line whose keyword ends where every ssh release ends it: no quote or
# backslash in or right after it, which ssh and the reader here split differently.
_WINDOWS_PLAIN_LINE_RE = re.compile(r"[A-Za-z0-9]+(?:[ \t]*=[ \t]*|[ \t]+)[^ \t=].*")
_WINDOWS_FORWARD_AGENT_RE = re.compile(r"forwardagent[ \t=]+(?:yes|no)", re.IGNORECASE)
# The ssh options and words a Windows command may hold beside its destination: none
# names a config, a route, an address family (it can change the name ssh looks up), a
# program or a shell operator.
_WINDOWS_OPTION = (
    r"(?: +(?:-[AaCfGgKkNnqTtVvXxYy]+|-[pli] *[\w.:/~-]+|-o *(?i:BatchMode|ConnectTimeout"
    r"|LogLevel|ServerAliveCountMax|ServerAliveInterval|StrictHostKeyChecking)=[\w-]+))*"
)
_WINDOWS_ARGUMENTS = (
    _WINDOWS_OPTION
    + r" +(?:\w[\w.-]*@)?(?P<host>[A-Za-z0-9][\w.-]*)"
    + _WINDOWS_OPTION
    + r"(?: +[\"']?[\w./][\w ./:=,+'\"\\-]*)?"
)
# The word shapes of a plain ProxyCommand (``_plain_proxy_command``), and the
# clients it must not name because they route through ssh config, not DNS.
_PROXY_PROGRAM_RE = re.compile(r"(?:/[A-Za-z0-9_.+-]+)+|[A-Za-z][A-Za-z0-9_.+-]*")
_PROXY_DESTINATION_RE = re.compile(r"%h(?::%p)?|(?i:tcp[46]?):%h:%p")
_PROXY_WORD_RE = re.compile(r"[A-Za-z][A-Za-z-]*|-|%p")
_SSH_CONFIG_CLIENTS = frozenset(
    {"ssh", "scp", "sftp", "rsync", "slogin", "autossh", "dbclient", "mosh", "sshpass"}
)


class _Unknowable(Exception):
    """The config cannot be read in full, so nothing is proven."""


@dataclass
class _Block:
    """One ``Host`` or ``Match`` section, or the lines before any of them."""

    kind: str  # "all", "host" or "match"
    patterns: "list[str]"
    routes: bool = False  # it sets one of _DESTINATION_KEYS
    # The same, less exact ``ProxyCommand none`` lines: such a line makes a hop
    # connect directly, but ssh keeps the first ProxyCommand it reads, so for a
    # target's spellings it can still decide which later route each one gets.
    hop_routes: bool = False


def destination_for_the_proven_client(command: str) -> str:
    """The host *command* connects to, lowercased, if it does nothing but run the ssh client
    the proof asks, on Windows; empty for any other command.

    That is one plain line naming the system's ``ssh.exe`` by its full path. A bare
    ``ssh`` can be another client with a system config of its own (Git for Windows'
    in a Git Bash), and so can the one a ``git`` command starts. Outside quotes only
    forward slashes count, since Git Bash drops a backslash there. That client starts the
    ``ssh`` of a ``ProxyCommand`` from its own folder first, so the hop is the same one.
    """
    ssh = platform_compat.trusted_system_bin_quiet("ssh")
    if not ssh:
        return ""
    parts = [re.escape(part) for part in re.split(r"[\\/]", ssh)]
    bare, quoted = "/".join(parts), r"[\\/]".join(parts)
    line = rf"(?:& *)?(?i:{bare}|\"{quoted}\"|'{quoted}'){_WINDOWS_ARGUMENTS}"
    found = re.fullmatch(line, command.strip(" \t\r\n"), re.ASCII)
    # One trailing dot is a spelling the proof checks; more are left on and match no host.
    return found["host"].lower().removesuffix(".") if found else ""


def _same_folder(one: str, other: str) -> bool:
    return os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(other))


def _windows_profile() -> str:
    """The user profile folder Windows OpenSSH finds ``.ssh`` in: the registry's, not a variable's."""
    import winreg

    reg: Any = winreg  # mypy runs with ``--platform linux``, where winreg has no attributes
    sid = platform_compat.current_user_sid()
    name = rf"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\{sid}"
    with reg.OpenKey(reg.HKEY_LOCAL_MACHINE, name) as key:
        return os.path.expandvars(str(reg.QueryValueEx(key, "ProfileImagePath")[0]))


def _require_windows_include(pattern: str) -> None:
    """Raise _Unknowable when Windows OpenSSH could look for *pattern* somewhere else.

    It puts the ProgramData folder in place of ``__PROGRAMDATA__``, asks Windows for the
    home of a ``~name``, and takes a relative or ``~`` pattern from ``HOME``, which Git
    Bash sets from ``HOMEDRIVE`` and ``HOMEPATH``.
    """
    if "__programdata__" in pattern.lower() or re.match(r"~[^\\/]", pattern):
        raise _Unknowable(pattern)
    if _WINDOWS_DRIVE_PATH_RE.fullmatch(pattern):
        return
    env = os.environ
    for home in (env.get("HOME"), env.get("HOMEDRIVE", "") + env.get("HOMEPATH", "")):
        if home and not _same_folder(home, os.path.expanduser("~")):
            raise _Unknowable(pattern)


def _windows_looks_up(line: str) -> bool:
    """True for a config line that can make ``ssh -G`` look up a path or an account.

    ``ssh -G`` looks up the socket path of ``ForwardAgent`` before it prints, and the
    account of a ``~name`` in several options. A share refuses in any option.
    """
    text = line.strip()
    if not text or text.startswith("#"):
        return False
    if _WINDOWS_REMOTE_WORD_RE.search(text.replace('"', "").replace("'", "")):
        return True
    return _keyword(text) == "forwardagent" and not _WINDOWS_FORWARD_AGENT_RE.fullmatch(text)


def _config_roots() -> "list[tuple[str, str]]":
    """The files ``ssh -G`` reads by default, each with its Include base directory."""
    ssh_dir = os.path.join(os.path.expanduser("~"), ".ssh")
    if IS_WINDOWS:
        if not _same_folder(_windows_profile(), os.path.expanduser("~")):
            raise _Unknowable(ssh_dir)
        system_dir = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "ssh")
    else:
        system_dir = str(pathlib.Path(os.sep, "etc", "ssh"))
    return [
        (os.path.join(ssh_dir, "config"), ssh_dir),
        (os.path.join(system_dir, "ssh_config"), system_dir),
    ]


def _bare(line: str) -> str:
    """*line* lowercased with every quote and backslash removed, as ssh reads a word."""
    return line.replace('"', "").replace("'", "").replace("\\", "").lower()


def _keyword(line: str) -> str:
    """The keyword ssh reads from *line*, even when it is quoted or escaped."""
    words = _ssh_config_words(_bare(line))
    return words[0] if words else ""


def _connects_directly(line: str) -> bool:
    """True for exactly ``ProxyCommand none``, which every OpenSSH release reads as no proxy.

    Only the unquoted lowercase value alone counts: some releases compare it
    case-sensitively, and ``"none"`` or a trailing comment is a command. ``ProxyJump
    none`` is not one: OpenSSH 7.x and older jump through a host named ``none``.
    """
    key = "proxycommand"
    if line[: len(key)].lower() != key:
        return False
    value = line[len(key) :].strip(" \t")
    if value.startswith("="):
        value = value[1:].lstrip(" \t")
    return value == "none"


def _is_match_exec(line: str) -> bool:
    """True for a ``Match`` line that could hold an ``exec`` criterion in any spelling."""
    return _keyword(line) == "match" and "exec" in _bare(line)


def _has_match_exec(text: str) -> bool:
    return any(_is_match_exec(line.strip()) for line in text.splitlines())


def _sandbox_mode() -> "str | None":
    """The tier the agent's own commands run at, after the governance clamp.

    ``"off"`` is returned as is: the operator chose no Kiro Crew sandbox, so the
    proof reads and runs unconfined. What it learns is one allow-or-refuse answer,
    still held to every own-host check below. None when a sandbox tier was asked
    for but no backend can confine it, so nothing is read or run. Windows has no
    backend at any tier, so there the unsandboxed-exec setting decides, here before
    any path is looked up and in :func:`_run_sandboxed` before every spawn.
    """
    from kiro_crew import sandbox_tiers, sandbox_unavailable, sandbox_wrap

    mode = sandbox_tiers.effective_sandbox_mode(sandbox_tiers.configured_sandbox_mode())
    if IS_WINDOWS:
        return mode if sandbox_unavailable._allow_unsandboxed_exec() else None
    if mode != "off" and sandbox_wrap.detect_backend(mode) == "none":
        return None
    return mode


def _run_sandboxed(
    argv: "list[str]", mode: str, *, input: "bytes | None" = None
) -> "subprocess.CompletedProcess[bytes] | None":
    """*argv* run inside the agent's sandbox at *mode*, its output as bytes; None on a spawn failure.

    Nothing could confine it on Windows, so there None too, at every tier, unless
    unsandboxed exec is allowed at this moment. The chokepoint holds any governance floor.
    """
    from kiro_crew import sandbox_rlimit, sandbox_spawn, sandbox_unavailable

    if IS_WINDOWS and not sandbox_unavailable._allow_unsandboxed_exec():
        return None
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.path.expanduser("~")}
    if IS_WINDOWS:
        for key in ("SYSTEMROOT", "USERPROFILE", "PROGRAMDATA"):
            if key in os.environ:
                env[key] = os.environ[key]
    cleanup: "str | None" = None
    try:
        wrapped, env, cleanup = sandbox_spawn.sandboxed_spawn_argv(argv, mode, env=env)
        return sandbox_rlimit.run_limited(
            wrapped,
            stdin=subprocess.DEVNULL if input is None else None,
            input=input,
            capture_output=True,
            timeout=_SSH_G_TIMEOUT_SECS,
            env=env,
            check=False,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return None
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass


def _require_local_drive(path: str) -> None:
    """Require a local Windows drive and reject links without following their targets.

    Check ancestors first so probing the leaf cannot cross a link to a share.
    """
    from kiro_crew import windows_acl

    if not _WINDOWS_DRIVE_PATH_RE.fullmatch(path) or not windows_acl.volume_is_local(path):
        raise _Unknowable(path)
    if platform_compat.first_linked_ancestor(
        path
    ) is not None or platform_compat.is_link_or_junction(path):
        raise _Unknowable(path)


def _windows_reader(script: str, path: str, *args: str) -> "list[str]":
    """Our own Python running *script* on *path*, which must be on a local drive."""
    _require_local_drive(path)
    return [sys.executable, "-I", "-S", "-c", script, path, *args]


def _read_in_sandbox(path: str, mode: str) -> "bytes | None":
    """Return bounded sandbox-visible bytes, or raise _Unknowable on read failure."""
    limit = str(_CONFIG_BYTES_MAX + 1)
    if IS_WINDOWS:
        argv = _windows_reader(_WINDOWS_READ_SCRIPT, path, limit)
    else:
        sh = platform_compat.trusted_system_bin("sh")
        head = platform_compat.trusted_system_bin("head")
        if not sh or not head:
            raise _Unknowable(path)
        argv = [sh, "-c", _READ_SCRIPT, "sh", path, limit, head]
    proc = _run_sandboxed(argv, mode)
    if proc is None:
        raise _Unknowable(path)
    if proc.returncode == _READ_MISSING and not proc.stdout:
        return None
    if proc.returncode != 0:
        raise _Unknowable(path)
    return bytes(proc.stdout)


def _glob_in_sandbox(pattern: str, mode: str) -> "list[str]":
    """Return sorted sandbox-visible glob matches; a literal path returns itself."""
    if not any(c in pattern for c in _GLOB_CHARS):
        return [pattern]
    if IS_WINDOWS:
        # Only ``*`` in the file name reads alike: for ``[`` Python ignores case and
        # OpenSSH does not, ``?`` is a character for Python and a byte for OpenSSH, and a
        # wildcard in a folder name could go through a link.
        if any(c in pattern for c in "?[") or "*" in os.path.dirname(pattern):
            raise _Unknowable(pattern)
        argv = _windows_reader(_WINDOWS_GLOB_SCRIPT, pattern)
    else:
        sh = platform_compat.trusted_system_bin("sh")
        if not sh:
            raise _Unknowable(pattern)
        argv = [sh, "-c", _GLOB_SCRIPT, "sh", pattern]
    proc = _run_sandboxed(argv, mode)
    if proc is None or proc.returncode != 0:
        raise _Unknowable(pattern)
    try:
        names = bytes(proc.stdout).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Unknowable(pattern) from exc
    found = sorted(name for name in names.split("\0") if name)
    # A match OpenSSH would leave out, for its case, refuses.
    if IS_WINDOWS and not all(
        fnmatch.fnmatchcase(name.replace("\\", "/"), pattern.replace("\\", "/")) for name in found
    ):
        raise _Unknowable(pattern)
    return found


def _read_config(
    path: str,
    base: str,
    depth: int,
    blocks: "list[_Block]",
    out: "list[str]",
    mode: str,
    required: bool,
    nested: bool = False,
) -> None:
    """Read sandbox-visible bytes into sections and a bounded snapshot.

    Top-level Includes are inlined with Match-all resets. An Include inside a
    Host or Match block is inlined into that block (*nested*), so its file may
    hold no Host or Match line of its own. Unsafe Match or Include forms raise
    _Unknowable; a missing required file does too.
    """
    if depth > _INCLUDE_DEPTH_MAX:
        raise _Unknowable(path)
    raw = _read_in_sandbox(path, mode)
    if raw is None:
        if required:
            raise _Unknowable(path)
        return
    if len(raw) > _CONFIG_BYTES_MAX:
        raise _Unknowable(path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Unknowable(path) from exc
    if IS_WINDOWS:
        # Windows OpenSSH skips one byte order mark, which would hide a first line
        # ``Match exec`` from the checks below, and ends the file at a Ctrl-Z.
        text = text.removeprefix("\ufeff")
        if text.startswith("\ufeff") or "\x1a" in text:
            raise _Unknowable(path)
    # NUL truncates OpenSSH lines; Python splits more whitespace than OpenSSH.
    if "\x00" in text or any(c.isspace() and c not in " \t\n" for c in text.replace("\r\n", "\n")):
        raise _Unknowable(path)
    if sum(len(line) for line in out) + len(text) > _SNAPSHOT_BYTES_MAX:
        raise _Unknowable(path)
    in_block = nested
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue
        if _is_match_exec(stripped):
            raise _Unknowable(path)
        if IS_WINDOWS and not _WINDOWS_PLAIN_LINE_RE.fullmatch(stripped):
            raise _Unknowable(path)
        words = _ssh_config_words(stripped)
        keyword = _keyword(stripped)
        if nested and keyword in ("match", "host"):
            raise _Unknowable(path)
        if keyword == "match":
            criteria = _ssh_config_words(_bare(stripped))[1:]
            while criteria:
                criterion = criteria.pop(0).lstrip("!")
                if criterion in ("host", "originalhost") and criteria:
                    criteria.pop(0)
                elif criterion not in ("all", "canonical", "final"):
                    raise _Unknowable(path)
            in_block = True
            blocks.append(_Block("match", words[1:]))
        elif keyword == "host":
            in_block = True
            blocks.append(_Block("host", words[1:]))
        elif keyword == "include":
            if IS_WINDOWS and re.search(r"\\[ \t\"']", stripped):
                raise _Unknowable(path)  # ssh joins what such a backslash escapes
            for pattern in words[1:]:
                if "%" in pattern or "$" in pattern:
                    raise _Unknowable(path)
                if IS_WINDOWS:
                    _require_windows_include(pattern)
                pattern = os.path.expanduser(pattern)
                if IS_WINDOWS and (pattern[:1] in ("/", "\\") or ":" in pattern):
                    # Rooted or naming a drive, so joining would change what it names.
                    _require_local_drive(pattern)
                elif not os.path.isabs(pattern):
                    pattern = os.path.join(base, pattern)
                for target in _glob_in_sandbox(pattern, mode):
                    _read_config(
                        target, base, depth + 1, blocks, out, mode, required=True, nested=in_block
                    )
                    if not in_block:
                        out.append(_MATCH_ALL)
                        blocks.append(_Block("all", []))
            continue
        elif keyword in _DESTINATION_KEYS:
            if not blocks:
                blocks.append(_Block("all", []))
            blocks[-1].routes = True
            if not _connects_directly(stripped):
                blocks[-1].hop_routes = True
        out.append(line)


def _config_snapshot(mode: str) -> "tuple[list[_Block], str] | None":
    """Read default configs in the sandbox; return None if any is unknowable."""
    blocks: "list[_Block]" = []
    out: "list[str]" = []
    try:
        for path, base in _config_roots():
            if out:
                out.append(_MATCH_ALL)
            blocks.append(_Block("all", []))
            if IS_WINDOWS:
                _require_local_drive(path)
            # A fixed default path, so this check names nothing the agent chose.
            required = os.path.lexists(path)
            _read_config(path, base, 0, blocks, out, mode, required)
    except _Unknowable:
        return None
    return blocks, "\n".join(out) + "\n"


def _host_pattern_matches(name: str, pattern: str) -> bool:
    """Match one Host word case-sensitively: only ``*`` and ``?`` are wildcards, as in OpenSSH."""
    return fnmatch.fnmatchcase(name, pattern.replace("[", "[[]"))


def _config_routes(name: str, blocks: "list[_Block]", *, hop: bool = False) -> bool:
    """True if a section that applies to *name* sets a destination key.

    For a *hop*, an exact ``ProxyCommand none`` line does not count. Match
    sections are conservatively assumed to apply, without evaluating them.
    A section counts when it applies to the name as written or lowercased.
    """
    for block in blocks:
        if not (block.hop_routes if hop else block.routes):
            continue
        if block.kind in ("all", "match"):
            return True
        for spelling in {name, name.lower()}:
            if any(
                p.startswith("!") and _host_pattern_matches(spelling, p[1:]) for p in block.patterns
            ):
                continue
            if any(
                not p.startswith("!") and _host_pattern_matches(spelling, p) for p in block.patterns
            ):
                return True
    return False


def _spelling_could_reroute(host: str, blocks: "list[_Block]") -> bool:
    """True if a case or trailing-dot spelling of *host* could take a different route.

    The gate checks only the lowercased, dot-stripped name, but OpenSSH matches
    Host words on the typed spelling. Every spelling must see the same routing
    sections, except one section that applies to *host* itself with nothing
    routing after it (``Host desktop-*`` with a ``ProxyJump``).
    """
    spellings = (host, host + ".")

    def some(p: str) -> bool:
        return any(_host_pattern_matches(s, p.lower()) for s in spellings)

    def every(p: str) -> bool:
        return not any(c.isalpha() for c in p) and all(
            _host_pattern_matches(s, p) for s in spellings
        )

    partial = False
    for block in blocks:
        if not block.routes:
            continue
        if block.kind != "host":
            if partial or block.kind == "match":
                return True
            continue
        positive = [p for p in block.patterns if not p.startswith("!")]
        negated = [p[1:] for p in block.patterns if p.startswith("!")]
        if not any(some(p) for p in positive) or any(every(p) for p in negated):
            continue
        if any(every(p) for p in positive) and not any(some(p) for p in negated):
            if partial:
                return True
            continue
        if partial or not _config_routes(host, [block]):
            return True
        partial = True
    return False


def _addresses(name: str) -> "list[ipaddress.IPv4Address | ipaddress.IPv6Address] | None":
    """The addresses DNS gives *name*: empty for "no such name", None on any other failure."""
    from .argv_floor_hosts import _NO_SUCH_NAME_ERRNOS

    try:
        infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        return [] if exc.errno in _NO_SUCH_NAME_ERRNOS else None
    except (OSError, UnicodeError):
        return None
    out = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            return None
        mapped = getattr(ip, "ipv4_mapped", None)
        out.append(mapped if mapped is not None else ip)
    return out


def _hop_host(word: str) -> str:
    """A single literal ``[user@]host[:port]`` hop; empty when not understood."""
    if word.count("@") > 1:
        return ""
    if "@" in word:
        user, word = word.split("@")
        if not user or any(not (c.isascii() and (c.isalnum() or c in "_.-")) for c in user):
            return ""
    if "[" in word or "]" in word:
        # OpenSSH matches Host blocks on the bracketed spelling; not proven here.
        return ""
    if word.count(":") == 1:
        word, port = word.split(":")
        if not port.isdigit():
            return ""
    return word


def _is_literal_host(host: str) -> bool:
    """True for a nonempty hostname or IP with no shell syntax or leading option."""
    return (
        bool(host)
        and not host.startswith("-")
        and all(c.isascii() and (c.isalnum() or c in "_.-:") for c in host)
    )


def _hop_is_remote(host: str, blocks: "list[_Block]") -> bool:
    """Prove one literal destination through the floor's live IP-host guard."""
    from .argv_floor_hosts import _host_is_self

    if not _is_literal_host(host) or _host_is_self(host.lower(), dns_fallback=False):
        return False
    if _config_routes(host, blocks, hop=True):
        return False
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        addrs = _addresses(host) or []
    return bool(addrs) and all(not _host_is_self(str(ip)) for ip in addrs)


def _ssh_w_host(value: str) -> str:
    """The host in exactly ``ssh [-q] -W %h:%p host``, with either option order."""
    words = value.split()
    if not words or words[0] != "ssh":
        return ""
    if words.count("-q") == 1:
        words.remove("-q")
    if len(words) != 4:
        return ""
    if words[1:3] == ["-W", "%h:%p"]:
        target = words[3]
    elif words[2:] == ["-W", "%h:%p"]:
        target = words[1]
    else:
        return ""
    if target.count(":") == 1 or ("]" in target and not target.endswith("]")):
        return ""
    return _hop_host(target)


def _is_network_name(host: str) -> bool:
    """True for an IP literal or a dotted name: one a proxy dials, not a proxy-side id.

    A name holding ``:`` that is not an IP literal is refused: a proxy may read it as
    an address type of its own (``tcp:127.0.0.1:22``, ``unix-connect:a.sock``).
    """
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return ":" not in host and "." in host.strip(".")


def _plain_proxy_command(value: str) -> bool:
    """True for a ProxyCommand that runs one plain program dialing ``%h``, not an ssh client.

    The first word is the program, a bare name or an absolute path. Every other word is
    a destination (``%h``, ``%h:%p``, ``tcp:%h:%p``, ``tcp4:%h:%p`` or ``tcp6:%h:%p``
    with a case-insensitive TCP prefix), ``%p``, ``-``, or a word of letters and
    hyphens. No options except bare ``-`` are accepted. So no word but
    a destination can spell a dotted name, an IP literal or a number, and none holds
    shell syntax. A word of letters may still be a host: it must not be this machine
    by name or by any address DNS gives it, and must not name a client that reads ssh
    config (those qualify only as ``ssh -W``).
    """
    from .argv_floor_hosts import _host_is_self

    words = value.split()
    if len(words) < 2 or not _PROXY_PROGRAM_RE.fullmatch(words[0]):
        return False
    names = [words[0].rsplit("/", 1)[-1].lower().removesuffix(".exe")]
    has_destination = False
    for word in words[1:]:
        if _PROXY_DESTINATION_RE.fullmatch(word):
            has_destination = True
        elif not _PROXY_WORD_RE.fullmatch(word):
            return False
        elif word[0] != "-" and word != "%p":
            names.append(word.lower())
    if not has_destination:
        return False
    for name in names:
        if name in _SSH_CONFIG_CLIENTS or _host_is_self(name, dns_fallback=False):
            return False
    for name in names[1:]:
        found = _addresses(name)
        if found is None or any(_host_is_self(str(ip)) for ip in found):
            return False
    return True


def _final_host_is_not_self(hostname: str) -> bool:
    """True for a literal name or IP that is not this machine by name or by any address.

    A temporary or unknown resolver failure proves nothing, so it refuses. A name with
    no DNS answer passes: a proxy resolves it.
    """
    from .argv_floor_hosts import _host_is_self

    # A known own name refuses even when only the hop's DNS resolves it.
    if not _is_literal_host(hostname) or _host_is_self(hostname.lower(), dns_fallback=False):
        return False
    try:
        addrs = [ipaddress.ip_address(hostname)]
    except ValueError:
        found = _addresses(hostname)
        if found is None:
            return False
        addrs = found
    return not any(_host_is_self(str(ip)) for ip in addrs)


def _hop_reached_by_plain_proxy(hop: str, snapshot: str, mode: str) -> bool:
    """Prove a hop whose own route is one plain ProxyCommand, with the checks a final host gets.

    The hop's effective route must be a plain ProxyCommand and nothing else, dialing a
    literal network name that is not this machine.
    shortcut: one hop level only (the hop's own route is never another ``ssh -W``).
    """
    if not _final_host_is_not_self(hop):
        return False
    route = _ssh_g(hop, snapshot, mode)
    if route is None or route.get("proxyjump", "").lower() not in ("", "none"):
        return False
    hostname = route.get("hostname", "")
    return (
        _is_network_name(hostname)
        and _final_host_is_not_self(hostname)
        and _plain_proxy_command(route.get("proxycommand", ""))
    )


def _ssh_g(host: str, snapshot: str, mode: str) -> "dict[str, str] | None":
    """Parse route keys from sandboxed ``ssh -G``, with checked config bytes on stdin.

    Windows has no /dev/stdin, so there the bytes go in a file in a new folder in
    the user's own ssh folder, which only the user can open: no temporary folder
    (which may be shared, or on the network) is touched, and the folder's leading dot
    keeps an ``Include */config`` from matching it. The bytes hold no
    ``Match exec``, the one line that makes ``ssh -G`` run a command.
    None when it did not answer.
    """
    if _has_match_exec(snapshot):
        return None
    if IS_WINDOWS and any(_windows_looks_up(line) for line in snapshot.splitlines()):
        return None
    ssh = platform_compat.trusted_system_bin("ssh")
    if not ssh:
        return None
    data = snapshot.encode("utf-8")
    if IS_WINDOWS:
        parent = _config_roots()[0][1]
        _require_local_drive(parent)
        with tempfile.TemporaryDirectory(
            prefix=".kc-ssh-route-", dir=parent, ignore_cleanup_errors=True
        ) as folder:
            platform_compat.restrict_dir_to_owner(folder)
            name = os.path.join(folder, "config")
            with open(name, "wb") as fh:
                fh.write(data)
            proc = _run_sandboxed([ssh, "-G", "-F", name, "--", host], mode)
    else:
        proc = _run_sandboxed([ssh, "-G", "-F", "/dev/stdin", "--", host], mode, input=data)
    if proc is None or proc.returncode != 0:
        return None
    route: "dict[str, str]" = {}
    for line in bytes(proc.stdout).decode("utf-8", "replace").splitlines():
        key, _, value = line.strip().partition(" ")
        key = key.lower()
        if key in _ROUTE_KEYS and key not in route:
            route[key] = value.strip()
    return route


def route_is_not_self(host: str) -> bool:
    """True only when ssh's effective config proves no hop to *host* is this machine."""
    try:
        # A sandbox tier no backend can confine: nothing is read or run.
        mode = _sandbox_mode()
        if mode is None or platform_compat.trusted_system_bin("ssh") is None:
            return False
        scanned = _config_snapshot(mode)
        if scanned is None:
            return False
        blocks, snapshot = scanned
        if _spelling_could_reroute(host, blocks):
            return False
        route = _ssh_g(host, snapshot, mode)
        if route is None or not route.get("hostname"):
            return False
        hostname = route["hostname"]
        proxyjump = route.get("proxyjump", "")
        proxycommand = route.get("proxycommand", "")
        has_jump = proxyjump.lower() not in ("", "none")
        has_command = proxycommand.lower() not in ("", "none")
        if (has_jump or has_command) and not _final_host_is_not_self(hostname):
            return False
        if has_jump:
            return not has_command and _hop_is_remote(_hop_host(proxyjump), blocks)
        if has_command:
            hop = _ssh_w_host(proxycommand)
            if hop:
                return _hop_is_remote(hop, blocks) or _hop_reached_by_plain_proxy(
                    hop, snapshot, mode
                )
            return _is_network_name(hostname) and _plain_proxy_command(proxycommand)
        return hostname.lower() != host.lower() and _hop_is_remote(hostname, blocks)
    except Exception:
        return False
