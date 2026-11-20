"""The owner's list of loopback ports that tunnel to another machine.

``sandbox-escape-ssh-self`` refuses an ssh/scp/sftp/rsync whose target is this
machine, a loopback address included, because the far side of ``ssh localhost`` is
a login shell outside the agent sandbox. A loopback port can instead be one end of a
port-forward tunnel the operator holds open (an SSM or ``ssh -L`` session, a reverse
tunnel), whose far side is another machine. Nothing on the command line tells the two
apart, so the operator says which ports are tunnels.

The list lives in the keystone ``denied_commands.json`` under
:data:`PORTS_KEY`. That file is ``READONLY`` in every agent sandbox and served from its
gateway-endorsed copy (``config.loosening_provenance``), so a sandboxed process cannot
add a port; only the owner's own CLI (``kirocrew security ssh-ports``) writes it, and
the Settings Apply of a hand edit that changes it needs the machine owner
(``dashboard.handlers.ssh_forwarded_ports.may_change_ports``). There is deliberately no
HTTP writer and no MCP tool for it.

A command is let through (:func:`exempt_ports`) only when ALL of these hold:

* the whole command is one simple ssh, scp, sftp or rsync invocation: no separator,
  pipe, redirect, subshell or command substitution outside quotes, and no
  environment prefix or wrapper program;
* the host is not Windows: there a command runs under cmd.exe or PowerShell, whose
  quoting and expansion this bash reader does not model, so the list never applies;
* no word is one bash rewrites: no ``$`` form (``$VAR``, ``${...}``, ``$'...'``,
  ``$"..."``), backquote or backslash outside single quotes, and no unquoted glob
  (``*``, ``?``, ``[``), ``~``, ``#`` or ``!``; nor one a Windows shell rewrites: no
  ``^`` or ``%`` outside single quotes and no word starting with ``@``;
* ssh reads no configuration file: the command carries exactly one ``-F none``
  (or ``-F /dev/null``), for rsync inside its ``-e ssh``. ``~/.ssh/config`` and
  ``/etc/ssh/ssh_config`` can set a ``ProxyCommand``, ``ProxyJump`` or ``Hostname``
  for ``localhost`` that sends the call to this machine's sshd, and the agent can
  read and write ``~/.ssh`` on the standard tier, so a config this reader cannot
  see gives no exemption;
* every option it carries is one this reader models (no other ``-F``, ``-J``, ``-S``,
  ``-W``, no ``-o ProxyCommand``/``ProxyJump``/``Hostname``/``Control*``, no rsync
  daemon forms; an option outside the reader's known no-value and value-taking sets,
  rsync's included, refuses because it may take the next word), so the destination
  is the one the command names, and every option comes before the destination or
  first operand; rsync's remote shell and ``--rsync-path`` are each given at most
  once;
* it forwards nothing: no ``-L``, ``-R``, ``-D`` or ``LocalForward``,
  ``RemoteForward``, ``DynamicForward`` (lifting the destination refusal also skips
  the floor's check of a forward to this machine);
* no word is a URL (``ssh://``, ``scp://``, ``sftp://``, ``rsync://``), whatever its
  port: OpenSSH ends a URL's user at its first ``@`` anywhere in the URL, path
  included, so a URL can name one host to a reader and connect to another; use ``-p``
  or ``-P`` instead;
* every destination it names is ``localhost``, ``127.0.0.1`` or ``::1``, bracketed
  or not: the addresses a local tunnel listens on. Any other loopback spelling
  (``127.0.0.2``, ``127.1``, ``0x7f000001``, ``::ffff:127.0.0.1``) keeps the
  refusal, since the same port there is a socket any local program could hold. A
  scp/sftp/rsync operand's host is read only from the part before its first
  host/path colon, so an ``@`` in the path never moves it;
* the command has an explicit port (``-p``, ``-P`` for scp/sftp, ``-o Port=`` or the
  ``-p`` of rsync's ``-e ssh``), which applies to every connection it opens, and
  every port it names is on the list. A port is never read from ssh_config.

Anything else keeps today's refusal. With an empty list nothing changes.
"""

from __future__ import annotations

import logging
import shlex

logger = logging.getLogger("kiro_crew.security")

#: The key in ``denied_commands.json`` that holds the list.
PORTS_KEY = "ssh_self_forwarded_ports"
#: The floor rule the list narrows.
RULE_ID = "sandbox-escape-ssh-self"
#: The SEL ``deny_exception`` mechanism a use of the list records.
MECHANISM = "ssh_self_forwarded_port"
#: The port the local sshd listens on by default; never a tunnel port.
SSHD_DEFAULT_PORT = 22

# ── Port values ──


def parse_port(value: object) -> int:
    """*value* as an allowed list port, or ``ValueError`` naming why it is not.

    An integer 1-65535 other than 22. A ``bool`` is not an integer here, and a
    string is read only when it is plain decimal digits (the CLI's argument).
    """
    if isinstance(value, bool):
        raise ValueError("a port must be a whole number")
    if isinstance(value, str):
        if not value.isascii() or not value.isdigit():
            raise ValueError("a port must be a whole number")
        value = int(value)
    if not isinstance(value, int):
        raise ValueError("a port must be a whole number")
    if not 1 <= value <= 65535:
        raise ValueError("a port must be between 1 and 65535")
    if value == SSHD_DEFAULT_PORT:
        raise ValueError("port 22 is where this machine's own sshd listens, so it cannot be listed")
    return value


def ports_from_state(state: object) -> frozenset[int]:
    """The listed ports in a ``denied_commands.json`` object; empty when malformed.

    A missing key is an empty list. A value that is not a list, or a list holding any
    entry :func:`parse_port` refuses, makes the WHOLE list empty and logs a warning:
    a list the gate cannot read entirely is not partly trusted.
    """
    if not isinstance(state, dict) or PORTS_KEY not in state:
        return frozenset()
    raw = state.get(PORTS_KEY)
    if not isinstance(raw, list):
        logger.warning("denied_commands.json %s is not a list; no port is listed", PORTS_KEY)
        return frozenset()
    try:
        # A file entry is a JSON number; only the CLI's argument is read from text.
        if any(not isinstance(entry, int) for entry in raw):
            raise ValueError("not a number")
        return frozenset(parse_port(entry) for entry in raw)
    except ValueError:
        logger.warning(
            "denied_commands.json %s holds an invalid port; no port is listed", PORTS_KEY
        )
        return frozenset()


def configured_ports() -> frozenset[int]:
    """The listed ports, read from the keystone as the gate enforces it.

    Through ``hooks.load_denied_commands_state``, which serves the gateway-endorsed
    copy where the sandbox seals the file. Any failure is an empty list.
    """
    try:
        from kiro_crew.hooks import load_denied_commands_state

        return ports_from_state(load_denied_commands_state())
    except Exception:
        logger.warning("could not read %s; no port is listed", PORTS_KEY, exc_info=True)
        return frozenset()


# ── Reading one command ──

_PROGRAMS = frozenset({"ssh", "scp", "sftp", "rsync"})
# The only destinations the list applies to (``_is_tunnel_destination``).
_TUNNEL_DESTINATIONS = frozenset({"localhost", "127.0.0.1", "::1"})
# URL forms of a destination, refused whatever their port: OpenSSH ends a URL's user at
# its first ``@`` anywhere in the URL, path included, so a URL reader can see a
# different host from the one OpenSSH connects to. rsync's daemon URL never uses ssh.
_URL_SCHEMES = ("ssh://", "scp://", "sftp://", "rsync://")
#: kiro-cli's display title for a shell call; the deny tiers judge ``Running: <cmd>``
#: as well as ``<cmd>``, so the reader reads through it exactly once.
_SHELL_TITLE_PREFIX = "Running: "
#: The ``-F`` values that make ssh read no configuration file.
_NO_CONFIG_FILES = frozenset({"none", "/dev/null"})
# Characters that end a simple command or start a redirect or subshell when they
# appear outside quotes.
_UNQUOTED_OPERATORS = frozenset(";&|<>(){}\n\r")
# Characters bash still rewrites outside quotes: a glob, a tilde prefix, a comment, and
# history expansion where it is on. ``$``, a backquote and a backslash are refused
# anywhere outside single quotes (``_plain_words``).
_UNQUOTED_EXPANSIONS = frozenset("*?[~#!")
# Characters refused anywhere outside single quotes: bash's ``$``, backquote and
# backslash, and cmd.exe's ``^`` escape and ``%`` expansion.
_ANYWHERE_UNREAD = frozenset("$`\\^%")

# ssh: options that take no value, options whose value this reader understands, and
# ``-o`` keys that cannot change where the connection goes. No forwarding option
# (``-L``/``-R``/``-D``, ``LocalForward``/``RemoteForward``/``DynamicForward``) is
# modelled: lifting the destination refusal also skips the floor's own check of a
# forward to this machine, so a command that forwards anything is never let through.
_SSH_FLAGS = frozenset("46AaCfgKkNnqsTtVvXxYy")
_SSH_VALUED = frozenset("pliocmbeF")
_SSH_O_KEYS = frozenset(
    {
        "port",
        "user",
        "identityfile",
        "identitiesonly",
        "stricthostkeychecking",
        "userknownhostsfile",
        "globalknownhostsfile",
        "serveraliveinterval",
        "serveralivecountmax",
        "connecttimeout",
        "connectionattempts",
        "batchmode",
        "loglevel",
        "passwordauthentication",
        "pubkeyauthentication",
        "preferredauthentications",
        "kbdinteractiveauthentication",
        "forwardagent",
        "forwardx11",
        "requesttty",
        "compression",
        "tcpkeepalive",
        "exitonforwardfailure",
        "hostkeyalias",
        "checkhostip",
        "addkeystoagent",
        "sendenv",
        "setenv",
    }
)
_SCP_FLAGS = frozenset("46ABCOpqRrTv")
_SCP_VALUED = frozenset("cilPoF")
_SFTP_FLAGS = frozenset("46AaCfNpqrv")
_SFTP_VALUED = frozenset("BbcilPRoF")
# rsync short options that take no value. Any short letter in neither this set nor
# ``_RSYNC_SHORT_VALUED`` refuses: an unknown option may take the next word.
_RSYNC_SHORT_FLAGS = frozenset("0468aAbcCdDEFghHiIJkKlLmnNoOpPqrRsStuUvWxXyz")
# rsync short options whose value is the next word when nothing follows them.
_RSYNC_SHORT_VALUED = frozenset("eBTfM@")
# rsync long options that take no value. Any long option in neither this set nor
# ``_RSYNC_LONG_VALUED`` refuses, abbreviations and ``--no-`` forms included: an
# unknown option may take the next word as its value and hide the real remote shell.
_RSYNC_LONG_FLAGS = frozenset(
    {
        "--verbose",
        "--quiet",
        "--checksum",
        "--archive",
        "--recursive",
        "--relative",
        "--no-implied-dirs",
        "--backup",
        "--update",
        "--inplace",
        "--append",
        "--append-verify",
        "--dirs",
        "--mkpath",
        "--links",
        "--copy-links",
        "--copy-unsafe-links",
        "--safe-links",
        "--munge-links",
        "--copy-dirlinks",
        "--keep-dirlinks",
        "--hard-links",
        "--perms",
        "--executability",
        "--acls",
        "--xattrs",
        "--owner",
        "--group",
        "--devices",
        "--specials",
        "--times",
        "--atimes",
        "--crtimes",
        "--omit-dir-times",
        "--omit-link-times",
        "--super",
        "--fake-super",
        "--sparse",
        "--preallocate",
        "--dry-run",
        "--whole-file",
        "--no-whole-file",
        "--one-file-system",
        "--existing",
        "--ignore-existing",
        "--remove-source-files",
        "--delete",
        "--delete-before",
        "--delete-during",
        "--delete-delay",
        "--delete-after",
        "--delete-excluded",
        "--ignore-errors",
        "--force",
        "--prune-empty-dirs",
        "--numeric-ids",
        "--ignore-times",
        "--size-only",
        "--fuzzy",
        "--compress",
        "--cvs-exclude",
        "--from0",
        "--protect-args",
        "--secluded-args",
        "--blocking-io",
        "--human-readable",
        "--progress",
        "--partial",
        "--delay-updates",
        "--itemize-changes",
        "--stats",
        "--8-bit-output",
        "--list-only",
        "--ipv4",
        "--ipv6",
    }
)
# rsync long options that take their value as the next word.
_RSYNC_LONG_VALUED = frozenset(
    {
        "--rsh",
        "--exclude",
        "--include",
        "--filter",
        "--rsync-path",
        "--exclude-from",
        "--include-from",
        "--files-from",
        "--temp-dir",
        "--compare-dest",
        "--copy-dest",
        "--link-dest",
        "--log-file",
        "--partial-dir",
        "--backup-dir",
        "--suffix",
        "--chmod",
        "--chown",
        "--timeout",
        "--contimeout",
        "--bwlimit",
        "--max-size",
        "--min-size",
        "--block-size",
        "--out-format",
        "--password-file",
        "--remote-option",
    }
)


class _Unread(Exception):
    """The command has a shape this reader does not model: no exemption."""


def _is_tunnel_destination(host: str) -> bool:
    """True for ``localhost``, ``127.0.0.1`` or ``::1``, bracketed or not.

    The list stores ports only, and the same port on another loopback address
    (``127.0.0.2``) is a socket any local program could hold.
    """
    name = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    return name.lower() in _TUNNEL_DESTINATIONS


def _windows_host() -> bool:
    """True on Windows, where a command runs under cmd.exe or PowerShell, not bash.

    Those shells read ``^``, ``%VAR%``, ``&`` and quotes in ways this bash reader does
    not model, so the reader cannot know the words ssh gets: the list never applies.
    """
    from kiro_crew.security import guest_platform as _guest_platform

    return bool(_guest_platform.reads_windows())


def _port(text: str) -> int:
    # Five digits cover 65535; a longer run is no port, and ``int`` on thousands of
    # digits raises ``ValueError`` rather than the reader's own refusal.
    if not text.isascii() or not text.isdigit() or len(text) > 5:
        raise _Unread
    return int(text)


def _plain_words(command: str) -> list[str]:
    """*command* split into words, or ``_Unread`` when it is not one simple command.

    Only text bash passes through unchanged is read: single-quoted text, and outside
    it no ``$`` (parameter, ``$'...'``, ``$"..."``, substitution), backquote or
    backslash, and outside double quotes too no operator, glob, tilde, comment or
    history character. Whatever bash would rewrite is a word this reader cannot know.
    A cmd.exe escape or expansion (``^``, ``%``) outside single quotes, and a word
    starting with ``@`` (a PowerShell splat), refuse on every OS too.
    """
    quote = ""
    for ch in command:
        if quote == "'":
            quote = "" if ch == "'" else quote
        elif ch in _ANYWHERE_UNREAD:
            raise _Unread
        elif quote == '"':
            if ch == '"':
                quote = ""
            elif ch == "!":
                raise _Unread
        elif ch in "'\"":
            quote = ch
        elif ch in _UNQUOTED_OPERATORS or ch in _UNQUOTED_EXPANSIONS:
            raise _Unread
    try:
        words = shlex.split(command, posix=True)
    except ValueError as exc:
        raise _Unread from exc
    if any(word.startswith("@") for word in words):
        raise _Unread
    return words


def _ssh_o_option(value: str, ports: list[int]) -> None:
    key, sep, rest = value.strip().partition("=")
    if not sep:
        key, _, rest = value.strip().partition(" ")
    key = key.strip().lower()
    if key not in _SSH_O_KEYS:
        raise _Unread
    if key == "port":
        ports.append(_port(rest.strip()))


def _options(
    args: list[str],
    i: int,
    flags: frozenset[str],
    valued: frozenset[str],
    ports: list[int],
    port_letter: str,
    configs: list[str],
) -> int:
    """Read the option word at *args[i]*; return the index after it and its value."""
    word = args[i]
    j = 1
    while j < len(word):
        letter = word[j]
        if letter in flags:
            j += 1
            continue
        if letter not in valued:
            raise _Unread
        value = word[j + 1 :]
        if not value:
            i += 1
            if i >= len(args):
                raise _Unread
            value = args[i]
        if letter == port_letter:
            ports.append(_port(value))
        elif letter == "F":
            configs.append(value)
        elif letter == "o":
            _ssh_o_option(value, ports)
        return i + 1
    return i + 1


def _ssh(
    args: list[str], ports: list[int], configs: list[str], *, need_host: bool = True
) -> list[str]:
    """The one destination of ssh; *ports* gets the command-wide ports.

    Every option must come before the destination: OpenSSH can read more options
    after the host, so any later word starting with ``-`` (a remote command's own
    flags included; quote the remote command as one word) gives no exemption.
    """
    i = 0
    while i < len(args) and args[i] != "--" and args[i].startswith("-") and len(args[i]) > 1:
        i = _options(args, i, _SSH_FLAGS, _SSH_VALUED, ports, "p", configs)
    if i < len(args) and args[i] == "--":
        i += 1
    if not need_host:
        if i != len(args):
            raise _Unread
        return []
    if i >= len(args) or any(word.startswith("-") for word in args[i + 1 :]):
        raise _Unread
    return [_strip_user(args[i])]


def _host_colon(word: str) -> int:
    """Index of the host/path colon of *word*, or ``-1`` for a local path.

    OpenSSH scp's ``colon()``, which rsync's hostspec parse matches: a ``/`` before
    the colon makes a local path, and inside ``[...]`` (at the start or right after an
    ``@``) a colon is part of the address; the separator is the ``:`` after ``]``. A
    leading colon is refused rather than read.
    """
    if word.startswith(":"):
        raise _Unread
    bracket = word.startswith("[")
    for i, ch in enumerate(word):
        if ch == "@" and word[i + 1 : i + 2] == "[":
            bracket = True
        elif ch == "]" and bracket and word[i + 1 : i + 2] == ":":
            return i + 1
        elif ch == ":" and not bracket:
            return i
        elif ch == "/":
            return -1
    if bracket:
        raise _Unread  # an address bracket with no ``]:`` after it
    return -1


def _strip_user(spec: str) -> str:
    """The host of ``[user@]host``: everything after its LAST ``@``."""
    return spec.rpartition("@")[2]


def _remote_host(word: str) -> "str | None":
    """Host of a scp/sftp/rsync operand, or ``None`` for a local path.

    The operand is cut at its host/path colon first, and only the part before it is
    ``[user@]host``: an ``@`` in the path never moves the host.
    """
    colon = _host_colon(word)
    if colon < 0:
        return None
    if word[colon + 1 : colon + 2] == ":":
        raise _Unread  # rsync daemon ``host::module``
    host = _strip_user(word[:colon])
    if not host:
        raise _Unread
    return host


def _copy(
    args: list[str],
    ports: list[int],
    configs: list[str],
    flags: frozenset[str],
    valued: frozenset[str],
) -> list[str]:
    """Each remote operand of scp as its own connection; *ports* gets the ``-P``.

    Every option must come before the first operand, as scp reads them.
    """
    operands: list[str] = []
    i = 0
    ended = False
    while i < len(args):
        word = args[i]
        if not ended and word == "--":
            ended = True
            i += 1
            continue
        if not ended and word.startswith("-") and len(word) > 1:
            if operands:
                raise _Unread  # an option after an operand
            i = _options(args, i, flags, valued, ports, "P", configs)
            continue
        operands.append(word)
        i += 1
    return _connections(operands)


def _connections(operands: list[str]) -> list[str]:
    """The host of each remote operand: one connection each."""
    hosts = (_remote_host(word) for word in operands)
    return [host for host in hosts if host is not None]


def _sftp(args: list[str], ports: list[int], configs: list[str]) -> list[str]:
    """The one destination of sftp, ``[user@]host[:path]``."""
    operands: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            operands.extend(args[i + 1 :])
            break
        if word.startswith("-") and len(word) > 1:
            if operands:
                raise _Unread  # an option after the destination
            i = _options(args, i, _SFTP_FLAGS, _SFTP_VALUED, ports, "P", configs)
            continue
        operands.append(word)
        i += 1
    if len(operands) != 1:
        raise _Unread
    word = operands[0]
    user, at, bare = word.partition("@") if word.count("@") == 1 else ("", "", word)
    if (
        bare.startswith("[")
        and bare.endswith("]")
        and bare.count("[") == 1
        and bare.count("]") == 1
        and not any(ch in user for ch in ":/[]")
    ):
        # A bare bracketed address, with at most one plain user before it. Any
        # host/path colon, slash or second ``@`` goes through ``_remote_host``,
        # which cuts at the host/path colon first.
        return [bare]
    host = _remote_host(word)
    if host is None:
        # No host/path colon: the whole word is ``[user@]host``, as ssh reads it.
        if "/" in word:
            raise _Unread
        host = _strip_user(word)
    return [host]


def _rsync(args: list[str], ports: list[int], configs: list[str]) -> list[str]:
    """The remote operands of rsync; *ports* gets the ``-p`` of its one ``-e ssh``.

    The remote shell and ``--rsync-path`` may each be given once, no option may
    follow an operand (rsync reads options anywhere on its command line), and every
    option must be one this reader models: an unknown one may take the next word as
    its value, so the reader could not tell which word is the remote shell. The remote
    shell must be plain space-separated words: rsync splits it on spaces only.
    """
    shell: "str | None" = None
    shells = paths = 0
    operands: list[str] = []
    i = 0
    ended = False
    while i < len(args):
        word = args[i]
        if operands and word.startswith("-"):
            raise _Unread  # an option after an operand
        if not ended and word == "--":
            ended = True
        elif not ended and word.startswith("--"):
            name, sep, value = word.partition("=")
            if name in _RSYNC_LONG_FLAGS:
                if sep:
                    raise _Unread  # a value on an option that takes none
            elif name not in _RSYNC_LONG_VALUED:
                raise _Unread  # not modelled: it may take the next word
            elif not sep:
                i += 1
                if i >= len(args):
                    raise _Unread
                value = args[i]
            if name == "--rsh":
                shell = value
                shells += 1
            elif name == "--rsync-path":
                paths += 1
        elif not ended and word.startswith("-") and len(word) > 1:
            for j, letter in enumerate(word[1:], start=1):
                if letter in _RSYNC_SHORT_FLAGS:
                    continue
                if letter not in _RSYNC_SHORT_VALUED:
                    raise _Unread  # not modelled: it may take the next word
                value = word[j + 1 :]
                if not value:
                    i += 1
                    if i >= len(args):
                        raise _Unread
                    value = args[i]
                if letter == "e":
                    shell = value
                    shells += 1
                break
        else:
            operands.append(word)
        i += 1
    if shell is None or shells != 1 or paths > 1:
        raise _Unread  # the default remote shell names no port; a second one hides one
    if any((ch.isspace() and ch != " ") or ch in "'\"\\" for ch in shell):
        # rsync splits the remote shell on plain spaces only, with quote rules of its
        # own: any other whitespace, a quote or a backslash may give ssh other words.
        raise _Unread
    shell_words = _plain_words(shell)
    if not shell_words or _program(shell_words[0]) != "ssh":
        raise _Unread
    _ssh(shell_words[1:], ports, configs, need_host=False)
    return _connections(operands)


def _program(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def loopback_ports(command: str) -> "frozenset[int] | None":
    """The explicit ports of a loopback-only ssh-family *command*, else ``None``.

    ``None`` when the command is not one plain ssh, scp, sftp or rsync invocation this
    reader models, when any word is a URL (:data:`_URL_SCHEMES`), when any destination
    is not ``localhost``, ``127.0.0.1`` or ``::1``, or when it names no port. One exact
    leading :data:`_SHELL_TITLE_PREFIX` is read through, so kiro-cli's
    ``Running: <command>`` title, which the deny tiers judge as a subject of its own,
    gets the verdict of the command it displays.
    """
    if command.startswith(_SHELL_TITLE_PREFIX):
        command = command[len(_SHELL_TITLE_PREFIX) :]
    try:
        words = _plain_words(command)
        if not words:
            return None
        program = _program(words[0])
        if program not in _PROGRAMS:
            return None
        args = words[1:]
        if any(word.lower().startswith(_URL_SCHEMES) for word in args):
            return None
        ports: list[int] = []
        configs: list[str] = []
        if program == "ssh":
            hosts = _ssh(args, ports, configs)
        elif program == "scp":
            hosts = _copy(args, ports, configs, _SCP_FLAGS, _SCP_VALUED)
        elif program == "sftp":
            hosts = _sftp(args, ports, configs)
        else:
            hosts = _rsync(args, ports, configs)
    except _Unread:
        return None
    # A config file can move the connection (``ProxyCommand``, ``Hostname``), so ssh
    # must read none: exactly one ``-F none`` or ``-F /dev/null``.
    if len(configs) != 1 or configs[0] not in _NO_CONFIG_FILES:
        return None
    # Every connection must go to a tunnel destination, and the command-wide ports
    # (``-p``, ``-P``, ``-o Port=``, rsync's ``-e ssh -p``) are the port of each one.
    if not hosts or not ports or not all(_is_tunnel_destination(host) for host in hosts):
        return None
    return frozenset(ports)


def lift_floor_hit(
    tool_name: str, lower: str, hit: "tuple[str, str | None]", floor_enabled: "set[str]"
) -> "tuple[tuple[str, str | None] | None, str | None]":
    """``(floor hit, exempted pattern)`` for ``is_denied`` after the owner's list.

    The ssh-to-self *hit* is lifted only when :func:`exempt_ports` lets *tool_name*
    through, no governance pin holds the rule on (read through the all-profile
    snapshot union, which is fail-soft and returns the pins it could resolve; only
    an accessor that raises keeps the refusal), no other self-protection floor refuses the command
    with this row left out, and the ``deny_exception`` audit was written; a failed
    write keeps the refusal. The caller then drops the exempted pattern from the
    regex tier for this call.
    """
    from kiro_crew.security import _submodule

    gate = _submodule("deny_gate")
    pattern = hit[1]
    if pattern is None:
        return hit, None
    try:
        pinned = RULE_ID in _submodule("denied_rules").pinned_builtin_command_ids_for_snapshot()
    except Exception:
        pinned = True
    ports = None if pinned else exempt_ports(tool_name)
    if ports is None:
        return hit, None
    # Only this row's loopback-destination refusal is waived here. Its other check, a
    # forward to this machine, never runs on a command that reaches this point: the
    # reader refuses every forwarding option, so there is no forward to check.
    rest = floor_enabled - {pattern}
    other = gate._self_protection_floor_hit(lower, tool_name, rest) or gate._windows_ssh_self_hit(
        lower, tool_name, rest
    )
    if other is not None:
        return other, None
    port_text = ",".join(str(p) for p in sorted(ports))
    # A critical write: the event lands on disk before the command runs, or the
    # emitter reports failure and the refusal stands (audit-or-deny).
    if not gate._emit_deny_exception_event(
        tool_name, pattern, MECHANISM, extra={"rule": RULE_ID, "port": port_text}, critical=True
    ):
        return hit, None
    return None, pattern


def exempt_ports(command: str, allowed: "frozenset[int] | None" = None) -> "frozenset[int] | None":
    """The listed ports *command* reaches, when the list lets it through, else ``None``.

    *allowed* defaults to :func:`configured_ports`, read only when the command is a
    loopback ssh-family invocation that names a port. Always ``None`` on Windows
    (:func:`_windows_host`).
    """
    if _windows_host():
        return None
    ports = loopback_ports(command)
    if ports is None:
        return None
    listed = configured_ports() if allowed is None else allowed
    if not listed or not ports <= listed:
        return None
    return ports
