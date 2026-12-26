"""What a Linux gateway with no desktop session needs before it runs a private desktop.

The private desktop is an X server, a session bus and an accessibility bus the gateway
starts for Computer Use when no desktop session is attached (a Remote Crew, for
example). Its apps run outside the agent's sandbox, so it starts only where all of
these hold, checked on every start and again while it runs (:func:`availability`):

* Linux, a process-group supervisor that can pin a member before it signals one
  (pidfd), and a gateway that is not root;
* the agent sandbox is in effect: Kiro Crew's own hidden-directory mask applies to the
  next spawn, nothing is delegated, unsandboxed exec is not allowed, and no live agent
  process the caller names runs unconfined (a session started while the sandbox was
  off keeps running unconfined);
* ``Xvfb``, ``dbus-daemon`` and the accessibility bus launcher resolve to root-owned
  files on a root-owned chain, the compiled GSettings schemas the launcher needs are
  present, and each accessibility bus config the launcher may read passes
  :func:`scan_a11y_config`;
* the longest socket path under the desktop's folder fits :data:`MAX_SOCKET_PATH_BYTES`,
  and that folder is still the directory recorded when the desktop was registered.

The package table (:data:`REQUIRED`, :data:`RECOMMENDED`) lives here once, with the
install hint built from ``/etc/os-release``, and so does the lock each start's folder
is held by (:func:`lock_folder`). Nothing here installs anything, and no check starts
a process.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.bounded_read import bounded_read_regular_file
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use.launch_linux import secure_chain
from kiro_crew.computer_use.types import PLATFORM_LINUX

#: The crew-home leaf the desktop's files live under (hidden in every sandbox mode).
LEAF = "computer-use-desktop"
#: Hex digits of the token naming one start's directory, ``g<token>``.
TOKEN_HEX_DIGITS = 8
#: The longest socket path below the leaf: the accessibility bus of the highest display
#: number an X server's ``-displayfd`` search can pick, in one start's directory.
LONGEST_SOCKET_TAIL = "g" + "f" * TOKEN_HEX_DIGITS + "/run/at-spi/bus_65535"
#: Under the 108 bytes of ``sun_path``, with room for a later name.
MAX_SOCKET_PATH_BYTES = 100

#: The accessibility bus configs the stock launcher may read, the one it prefers first.
A11Y_CONFIG_CANDIDATES: tuple[str, ...] = (
    "/etc/at-spi2/accessibility.conf",
    "/usr/share/defaults/at-spi2/accessibility.conf",
)
#: Where distributions install the accessibility bus launcher (not on any ``PATH``).
LAUNCHER_CANDIDATES: tuple[str, ...] = (
    "/usr/libexec/at-spi-bus-launcher",
    "/usr/libexec/at-spi2/at-spi-bus-launcher",
    "/usr/lib/at-spi2-core/at-spi-bus-launcher",
)
#: The compiled schemas: without them the launcher aborts at start.
SCHEMAS_COMPILED = "/usr/share/glib-2.0/schemas/gschemas.compiled"
OS_RELEASE = "/etc/os-release"

_A11Y_CONFIG_MAX_BYTES = 64 * 1024
_OS_RELEASE_MAX_BYTES = 16 * 1024
#: Elements that pull more configuration or service files into the bus.
_A11Y_REFUSED_ELEMENTS = ("include", "includedir", "standard_session_servicedirs")


@dataclass(frozen=True)
class Requirement:
    """One program the desktop needs, and the package that ships it."""

    program: str
    dnf: str
    apt: str


#: Needed to start at all.
REQUIRED: tuple[Requirement, ...] = (
    Requirement("Xvfb", "xorg-x11-server-Xvfb", "xvfb"),
    Requirement("dbus-daemon", "dbus-daemon", "dbus-daemon"),
    Requirement("at-spi-bus-launcher", "at-spi2-core", "at-spi2-core"),
    Requirement("GSettings schemas", "gsettings-desktop-schemas", "gsettings-desktop-schemas"),
)
#: Not needed to start: the GTK 3 accessibility bridge and a plain font.
RECOMMENDED: tuple[Requirement, ...] = (
    Requirement("GTK 3 accessibility bridge", "at-spi2-atk", "libatk-adaptor"),
    Requirement("DejaVu Sans font", "dejavu-sans-fonts", "fonts-dejavu-core"),
)

# Why the private desktop cannot start. The first group needs the owner to change the
# host or the gateway; the rest clear on their own or after an install.
REFUSED_NOT_LINUX = "not_linux"
REFUSED_ROOT = "root"
REFUSED_NO_PIDFD = "no_pidfd"
REFUSED_PIDFD_BLOCKED = "pidfd_blocked"
REFUSED_NO_SANDBOX = "no_sandbox"
REFUSED_UNSAFE_A11Y_CONFIG = "unsafe_a11y_config"
REFUSED_A11Y_BUS_OUTSIDE = "a11y_bus_outside"
REFUSED_UNSAFE_PROGRAM = "unsafe_program"
REFUSED_PATH_TOO_LONG = "path_too_long"
REFUSED_UNCONFINED_SESSION = "unconfined_session"
REFUSED_MISSING = "missing"
REFUSED_FOLDER_CHANGED = "folder_changed"
PERMANENT_REFUSALS = frozenset(
    {
        REFUSED_NOT_LINUX,
        REFUSED_ROOT,
        REFUSED_NO_PIDFD,
        REFUSED_PIDFD_BLOCKED,
        REFUSED_NO_SANDBOX,
        REFUSED_UNSAFE_A11Y_CONFIG,
        REFUSED_A11Y_BUS_OUTSIDE,
        REFUSED_UNSAFE_PROGRAM,
        REFUSED_PATH_TOO_LONG,
    }
)

ERR_NOT_LINUX = "The private desktop runs only on a Linux gateway."
ERR_ROOT = (
    "Computer Use's private desktop needs Kiro Crew to run as a regular user, not root. "
    "Start the gateway as a regular user to use it."
)
ERR_NO_PIDFD = (
    "The private desktop needs a Linux kernel with pidfd support (5.3 or later), so that "
    "every program it starts can be stopped."
)
ERR_PIDFD_BLOCKED = (
    "The private desktop needs the pidfd_open system call, so that every program it starts "
    "can be stopped, and a syscall filter on this host (a container's or sandbox's seccomp "
    "profile) refuses it. Run the gateway where that filter allows pidfd_open."
)
ERR_NO_SANDBOX = (
    "The private desktop needs the agent sandbox in effect: set agent.sandbox to a "
    "sandbox level, keep agent.sandbox_allow_unsandboxed_exec off, and run on a host "
    "where Linux user namespaces work."
)
ERR_UNCONFINED_SESSION = (
    "An agent session that started while the sandbox was off is still running. Restart "
    "Kiro Crew, then start the private desktop."
)
ERR_UNSAFE_A11Y_CONFIG = (
    "The accessibility bus config {path} cannot be used: {detail}. Restore the file the "
    "at-spi2-core package installs."
)
ERR_A11Y_BUS_OUTSIDE = (
    "The accessibility bus launcher {path} keeps its bus outside the private desktop's "
    "folder, so the private desktop cannot run on this computer. It needs a newer "
    "at-spi2-core, whose launcher puts its bus under XDG_RUNTIME_DIR."
)
ERR_UNSAFE_PROGRAM = (
    "{program} at {path} cannot be used: it or a folder above it is not owned by root, "
    "or others can change it."
)
ERR_PATH_TOO_LONG = (
    "Kiro Crew's data folder path is too long for the private desktop's sockets "
    "({length} of {limit} bytes). Use a shorter KIROCREW_HOME."
)
ERR_MISSING = "The private desktop needs programs this computer does not have: {programs}."
ERR_FOLDER_CHANGED = (
    "The private desktop's folder {path} was removed or replaced while the gateway ran. "
    "Restart the gateway to use the private desktop."
)


@dataclass(frozen=True)
class Programs:
    """The resolved programs and the accessibility bus config the launcher will read."""

    xvfb: str
    dbus_daemon: str
    launcher: str
    a11y_config: str


@dataclass(frozen=True)
class Availability:
    """Whether the private desktop may start now, and what to tell the owner if not.

    ``missing`` and ``install_hint`` are filled whatever the refusal is, so a status can
    say which programs to install even while another check refuses.
    """

    ok: bool
    refusal: str = ""
    reason: str = ""
    missing: tuple[str, ...] = ()
    install_hint: str = ""
    programs: "Programs | None" = None

    @property
    def permanent(self) -> bool:
        """True when only a change to the host or the gateway can clear the refusal."""
        return self.refusal in PERMANENT_REFUSALS


class UnsafeProgram(Exception):
    """A required program is present but not on a root-owned chain."""

    def __init__(self, program: str, path: str) -> None:
        super().__init__(ERR_UNSAFE_PROGRAM.format(program=program, path=path))


def leaf_path() -> Path:
    """The desktop's folder under Kiro Crew's data home."""
    from kiro_crew.config.paths import config_dir

    return config_dir() / LEAF


def read_leaf_identity(path: Path) -> "tuple[int, int] | None":
    """``(st_dev, st_ino)`` of *path* when it is this account's own private directory.

    Not followed through a link, and ``None`` for anything else: a link, a file, a folder
    another account owns or one others can open.
    """
    from kiro_crew.platform_compat import effective_uid

    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o077 or st.st_uid != effective_uid():
        return None
    return (st.st_dev, st.st_ino)


#: How a folder of the desktop is opened: never through a link, never inherited.
FOLDER_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def lock_folder(leaf_fd: int, name: str) -> int:
    """A descriptor of the start folder *name* in the leaf, holding its exclusive lock.

    The owner whose start made a folder holds this lock for as long as it keeps the
    folder, and the kernel drops it when that process ends, however it ends. ``-1``, and
    the folder must be left as it is, when another process holds the lock (as the
    desktop of another gateway on this data home does), when *name* is not a folder
    that opens without a link, when the lock cannot be taken, or when *name* names a
    different folder once the lock is held. Close-on-exec, so no program holds it.
    """
    from kiro_crew.platform_compat import try_acquire_lock

    try:
        fd = os.open(name, FOLDER_FLAGS, dir_fd=leaf_fd)
    except OSError:
        return -1
    try:
        if try_acquire_lock(fd, exclusive=True):
            held, named = os.fstat(fd), os.stat(name, dir_fd=leaf_fd, follow_symlinks=False)
            if (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino):
                return fd
    except OSError:
        pass
    os.close(fd)
    return -1


def file_identity(path: str) -> str:
    """``dev:ino:size:mtime_ns`` of the file *path* names, or ``""`` when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


def _secure_file(path: str) -> "str | None":
    """The real path of root-owned regular file *path* on a root-owned chain, or ``None``."""
    real = Path(os.path.realpath(path))
    if not real.is_file() or not secure_chain(real):
        return None
    return str(real)


def _program(found: "str | None", program: str) -> "str | None":
    if found is None:
        return None
    real = os.path.realpath(found)
    if not os.access(real, os.X_OK) or _secure_file(real) is None:
        raise UnsafeProgram(program, found)
    return real


def _first_present(candidates: Iterable[str]) -> "str | None":
    for candidate in candidates:
        if os.path.lexists(candidate):
            return candidate
    return None


def find_programs() -> "tuple[dict[str, str], tuple[Requirement, ...]]":
    """The required programs found, by :class:`Requirement` program name, and the missing ones.

    Raises :class:`UnsafeProgram` for one that is present but could be replaced by an
    account other than root.
    """
    from kiro_crew.platform_compat import trusted_system_bin_quiet

    found: dict[str, "str | None"] = {
        "Xvfb": _program(trusted_system_bin_quiet("Xvfb"), "Xvfb"),
        "dbus-daemon": _program(trusted_system_bin_quiet("dbus-daemon"), "dbus-daemon"),
        "at-spi-bus-launcher": _program(_first_present(LAUNCHER_CANDIDATES), "at-spi-bus-launcher"),
    }
    if os.path.lexists(SCHEMAS_COMPILED):
        if _secure_file(SCHEMAS_COMPILED) is None:
            raise UnsafeProgram("GSettings schemas", SCHEMAS_COMPILED)
        found["GSettings schemas"] = SCHEMAS_COMPILED
    else:
        found["GSettings schemas"] = None
    present = {name: path for name, path in found.items() if path is not None}
    missing = tuple(req for req in REQUIRED if req.program not in present)
    return present, missing


def scan_a11y_config(path: str) -> str:
    """Why accessibility bus config *path* cannot be used, or ``""`` when it can.

    Read bounded from a root-owned file on a root-owned chain and parsed with
    ``defusedxml``. Refused: a file that does not parse, declares an entity or is not
    a ``busconfig``; any ``include``, ``includedir`` or ``standard_session_servicedirs``;
    and a ``servicedir`` whose folder is not on a root-owned chain.
    """
    real = _secure_file(path)
    if real is None:
        return "it or a folder above it is not owned by root, or others can change it"
    try:
        data = bounded_read_regular_file(real, _A11Y_CONFIG_MAX_BYTES + 1)
    except OSError as exc:
        return f"it could not be read ({type(exc).__name__})"
    if len(data) > _A11Y_CONFIG_MAX_BYTES:
        return f"it is larger than {_A11Y_CONFIG_MAX_BYTES} bytes"
    from defusedxml import DefusedXmlException, ElementTree  # a core dependency

    try:
        root = ElementTree.fromstring(data)
    except (ElementTree.ParseError, DefusedXmlException):
        return "it is not a valid bus config"
    if root.tag != "busconfig":
        return "it is not a bus config"
    for element in root.iter():
        if element.tag in _A11Y_REFUSED_ELEMENTS:
            return f"it has a <{element.tag}> element"
        if element.tag == "servicedir":
            folder = (element.text or "").strip()
            if not folder:
                return "it has an empty <servicedir>"
            resolved = Path(os.path.realpath(os.path.join(os.path.dirname(real), folder)))
            if not resolved.is_dir() or not secure_chain(resolved):
                return f"its service folder {folder} is not on a root-owned chain"
    return ""


def _a11y_config() -> "tuple[str, str]":
    """``(the config the launcher reads, why a present candidate is refused)``.

    Every present candidate must pass: the launcher's choice between them is its own.
    """
    chosen = ""
    for candidate in A11Y_CONFIG_CANDIDATES:
        if not os.path.lexists(candidate):
            continue
        problem = scan_a11y_config(candidate)
        if problem:
            return "", ERR_UNSAFE_A11Y_CONFIG.format(path=candidate, detail=problem)
        chosen = chosen or candidate
    return chosen, ""


def _os_release_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep or not key or key.startswith("#"):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key] = value
    return fields


def _package_family(text: str) -> str:
    """``dnf``, ``apt`` or ``""`` for a system this table has no package names for."""
    fields = _os_release_fields(text)
    ids = {fields.get("ID", "").lower(), *fields.get("ID_LIKE", "").lower().split()}
    if ids & {"debian", "ubuntu"}:
        return "apt"
    if fields.get("ID", "").lower() == "amzn" and fields.get("VERSION_ID", "") == "2":
        return ""
    if ids & {"fedora", "rhel", "centos", "amzn"}:
        return "dnf"
    return ""


def install_hint(missing: "tuple[Requirement, ...]", os_release_text: str) -> str:
    """One line telling the owner how to install *missing*, or ``""`` when nothing is.

    The package manager comes from ``/etc/os-release``. A system this table has no names
    for gets the program names instead.
    """
    if not missing:
        return ""
    family = _package_family(os_release_text)
    if family == "":
        names = ", ".join(req.program for req in (*missing, *RECOMMENDED))
        return f"Install these programs with your system's package manager: {names}."
    required = " ".join(getattr(req, family) for req in missing)
    recommended = " ".join(getattr(req, family) for req in RECOMMENDED)
    return (
        f"Install them with: sudo {family} install -y {required} "
        f"(also recommended: {recommended})."
    )


def _read_os_release() -> str:
    try:
        return bounded_read_regular_file(OS_RELEASE, _OS_RELEASE_MAX_BYTES).decode(
            "utf-8", "replace"
        )
    except OSError:
        return ""


def _sandbox_in_effect() -> bool:
    """Kiro Crew's own mask applies to the next agent spawn and nothing runs without it."""
    from kiro_crew.sandbox_spawn import credential_mask_applies, spawn_delegates_masking
    from kiro_crew.sandbox_tiers import configured_sandbox_mode
    from kiro_crew.sandbox_unavailable import _allow_unsandboxed_exec

    try:
        return (
            credential_mask_applies(configured_sandbox_mode())
            and not spawn_delegates_masking()
            and not _allow_unsandboxed_exec()
        )
    except Exception:  # noqa: BLE001 -- an unreadable sandbox state is not in effect
        return False


def _unconfined(live_pids: Iterable[int]) -> bool:
    from kiro_crew.sandbox_spawn import unconfined_live_agent_pid

    pids = list(live_pids)
    try:
        return bool(pids) and unconfined_live_agent_pid(pids) is not None
    except Exception:  # noqa: BLE001 -- an unreadable process counts as unconfined
        return True


def availability(
    *,
    leaf_identity: "tuple[int, int] | None",
    live_pids: Iterable[int] = (),
    refused_launcher: str = "",
) -> Availability:
    """Whether the private desktop may start now. Never raises; blocking, off the loop.

    *leaf_identity* is what :func:`read_leaf_identity` gave when the desktop was
    registered in this process (``None`` when it was not, which refuses). *live_pids*
    are the agent processes running now. *refused_launcher* is the :func:`file_identity`
    of a launcher a start of this process found keeping its bus outside the folder:
    that file is refused for good, and a launcher replaced since is checked again.
    Every call reads the host again: nothing is cached here.
    """
    from kiro_crew import supervised_tree
    from kiro_crew.platform_compat import effective_uid

    if backend_mod.platform_id_for_current_os() != PLATFORM_LINUX:
        return Availability(False, REFUSED_NOT_LINUX, ERR_NOT_LINUX)
    try:
        present, missing_reqs = find_programs()
        unsafe = ""
    except UnsafeProgram as exc:
        present, missing_reqs, unsafe = {}, (), str(exc)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run refuses
        unsafe = f"The programs could not be checked ({type(exc).__name__})."
        present, missing_reqs = {}, ()
    missing = tuple(req.program for req in missing_reqs)
    hint = install_hint(missing_reqs, _read_os_release())

    def refused(code: str, reason: str) -> Availability:
        return Availability(False, code, reason, missing, hint)

    uid = effective_uid()
    if uid is None or uid == 0:
        return refused(REFUSED_ROOT, ERR_ROOT)
    if not supervised_tree.can_stop_a_tree():
        if supervised_tree.pidfd_refused_by_policy():
            return refused(REFUSED_PIDFD_BLOCKED, ERR_PIDFD_BLOCKED)
        return refused(REFUSED_NO_PIDFD, ERR_NO_PIDFD)
    if not _sandbox_in_effect():
        return refused(REFUSED_NO_SANDBOX, ERR_NO_SANDBOX)
    if unsafe:
        return refused(REFUSED_UNSAFE_PROGRAM, unsafe)
    config, problem = _a11y_config()
    if problem:
        return refused(REFUSED_UNSAFE_A11Y_CONFIG, problem)
    launcher = present.get("at-spi-bus-launcher", "")
    if refused_launcher and launcher and file_identity(launcher) == refused_launcher:
        return refused(REFUSED_A11Y_BUS_OUTSIDE, ERR_A11Y_BUS_OUTSIDE.format(path=launcher))
    leaf = leaf_path()
    length = len(os.fsencode(str(leaf / LONGEST_SOCKET_TAIL)))
    if length > MAX_SOCKET_PATH_BYTES:
        return refused(
            REFUSED_PATH_TOO_LONG,
            ERR_PATH_TOO_LONG.format(length=length, limit=MAX_SOCKET_PATH_BYTES),
        )
    if missing or not config:
        names = ", ".join(missing) or "an accessibility bus config"
        return refused(REFUSED_MISSING, ERR_MISSING.format(programs=names))
    if _unconfined(live_pids):
        return refused(REFUSED_UNCONFINED_SESSION, ERR_UNCONFINED_SESSION)
    if leaf_identity is None or read_leaf_identity(leaf) != leaf_identity:
        return refused(REFUSED_FOLDER_CHANGED, ERR_FOLDER_CHANGED.format(path=leaf))
    programs = Programs(
        xvfb=present["Xvfb"],
        dbus_daemon=present["dbus-daemon"],
        launcher=present["at-spi-bus-launcher"],
        a11y_config=config,
    )
    return Availability(True, missing=(), install_hint="", programs=programs)
