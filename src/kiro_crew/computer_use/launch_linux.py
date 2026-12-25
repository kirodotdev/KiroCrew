"""The Linux launch catalog: desktop entries from root-owned system directories only.

``computer_launch_app`` on Linux resolves a NAME through this catalog and starts
the program itself, under either driver. The downloaded driver's ``launch_app`` is
never called, because it accepts a command line, tries a name as a shell command
first and hands URLs and paths to ``xdg-open``.

What makes a desktop entry launchable:

* it lives directly in one of :data:`SYSTEM_APPLICATION_DIRS`, and the file and
  every directory above it are owned by root and not writable by group or
  others. ``~/.local/share/applications`` (and ``XDG_DATA_HOME`` in general) is
  user-writable, so an agent shell could plant an entry there: it is never read;
* ``Type=Application``, not ``NoDisplay``/``Hidden``, not ``Terminal=true``, not a
  terminal emulator (typing into a terminal would sidestep the shell command
  floor every ``bash`` call passes);
* its ``Exec`` program resolves, on a fixed system ``PATH``, to a root-owned file
  that no group or other user can replace. Field codes (``%f``, ``%U`` ...) are
  removed, so no document, URL or argument from the caller is ever passed.
"""

from __future__ import annotations

import configparser
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read_regular_file
from kiro_crew.computer_use import desktop_env, desktop_session, x11_wire
from kiro_crew.computer_use.types import (
    LAUNCH_POLL_INTERVAL_SECS,
    LAUNCH_WINDOW_TIMEOUT_SECS,
    TOOL_LIST_APPS,
    AmbiguousLaunchTarget,
    AppRef,
    ComputerUseError,
    LaunchIdentity,
    LaunchScript,
    NoSuchLaunchTarget,
)

SYSTEM_APPLICATION_DIRS: tuple[str, ...] = (
    "/usr/share/applications",
    "/usr/local/share/applications",
    "/var/lib/flatpak/exports/share/applications",
    "/var/lib/snapd/desktop/applications",
)

#: Catalog directories whose entries are symlinks by design, and the root-owned
#: tree each link must resolve inside. Flatpak exports every app's ``.desktop``
#: file as a link into ``/var/lib/flatpak/app/<id>/current/active/export/``.
SYMLINKED_DIR_ROOTS: dict[str, str] = {
    "/var/lib/flatpak/exports/share/applications": "/var/lib/flatpak",
}

#: What ``/proc/<pid>/exe`` ends with once the program file was replaced or removed.
_DELETED_SUFFIX = " (deleted)"
#: Bytes of a ``.flatpak-info`` read, far more than one holds.
_FLATPAK_INFO_BYTES = 64 * 1024
#: The NixOS system profile's desktop entries. The catalog does not read it, so an
#: empty catalog on a host that has it is the layout, not a missing app.
NIXOS_PROFILE_APPLICATIONS = "/run/current-system/sw/share/applications"
#: The PATH an Exec program is resolved on. Never the gateway's own PATH.
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin:/usr/games"

MAX_SUGGESTIONS = 5
#: Programs that start an app in a sandbox of their own (:func:`runs_own_sandbox`).
_OWN_SANDBOX_RUNNERS = frozenset({"flatpak", "snap"})
#: Interpreters an entry may start an app through, by name without the version, each
#: with its options whose value is the next word, and a pattern for the options that run
#: a module, code or stdin, so that no later word is the script (:func:`_script_word`).
_INTERPRETERS: dict[str, tuple[str, str]] = {
    "python": ("-W -X --check-hash-based-pycs", r"-([^-WX]*[cm]|$)"),
    "java": ("-p -cp -classpath --class-path --module-path --add-opens", r"--module(=|$)"),
    "gjs": ("-I -C", r"-c|--command(=|$)"),
    "mono": ("--config", r"-$"),
    "node": ("-r --require -C --import", r"-p?e?$|--(eval|print)(=|$)"),
    "perl": ("-I", r"-([^-CDFIMVdimx]*[eE]|$)"),
    "ruby": ("-I -r -C -E", r"-([^-CEFIKTWirx]*e|$)"),
}
#: Bytes of a program read for its ``#!`` line: what the kernel itself reads.
_SHEBANG_BYTES = 256
#: Bytes of one ``/proc/<pid>/cmdline`` read.
_CMDLINE_BYTES = 64 * 1024
#: Where Snap keeps its programs and apps.
_SNAP_ROOTS = ("/snap/", "/var/lib/snapd/")

_FIELD_CODE_RE = re.compile(r"%%|%[fFuUdDnNickvm]")

ERR_TERMINAL = (
    "'{name}' is a terminal; computer use does not open terminals, because typed text "
    "there would run as shell commands outside the command policy"
)
ERR_UNSAFE_PROGRAM = (
    "'{name}' cannot be launched: its program is not a root-owned file on the system "
    "path ({detail})"
)
ERR_LAYOUT_UNSUPPORTED = (
    "no application matches '{query}': computer use reads no applications on this host, "
    "which keeps them in the NixOS system profile ({path}), a folder it does not read: "
    "launching an app by name is not supported on this host, so another name will not "
    "help. Call {tool} if the app is already running"
)
ERR_FLATPAK_DISPLAY = (
    "'{name}' was not started: it is a Flatpak app, which reaches the X display through "
    "the display's socket file, and {detail}"
)
_DISPLAY_FILE_OTHER = "a process other than the X server answers at that file"
_DISPLAY_FILE_UNKNOWN = "the process that answers at that file cannot be identified from here"


@dataclass(frozen=True)
class DesktopEntry:
    name: str
    desktop_id: str
    argv: tuple[str, ...]
    terminal_emulator: bool
    path: str


def _secure_owner(path: Path) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    return st.st_uid == 0 and not (st.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def secure_chain(path: Path) -> bool:
    """*path* and each directory above it are root-owned and not group/other-writable."""
    current = path
    while True:
        if not _secure_owner(current):
            return False
        if current.parent == current:
            return True
        current = current.parent


def strip_field_codes(exec_line: str) -> "tuple[str, ...]":
    """``Exec`` split into argv with every ``%`` field code removed."""
    try:
        parts = shlex.split(exec_line)
    except ValueError:
        return ()
    argv: list[str] = []
    for part in parts:
        cleaned = _FIELD_CODE_RE.sub(lambda m: "%" if m.group(0) == "%%" else "", part)
        if cleaned:
            argv.append(cleaned)
    return tuple(argv)


def parse_entry(path: Path, desktop_id: str) -> "DesktopEntry | None":
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            parser.read_file(handle)
    except (OSError, configparser.Error):
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    sec = parser["Desktop Entry"]
    if sec.get("Type", "") != "Application":
        return None
    if sec.get("NoDisplay", "").lower() == "true" or sec.get("Hidden", "").lower() == "true":
        return None
    name = sec.get("Name", "").strip()
    argv = strip_field_codes(sec.get("Exec", ""))
    if not name or not argv:
        return None
    categories = sec.get("Categories", "")
    terminal = sec.get("Terminal", "").lower() == "true" or "TerminalEmulator" in categories
    return DesktopEntry(
        name=name, desktop_id=desktop_id, argv=argv, terminal_emulator=terminal, path=str(path)
    )


def _entry_file(path: Path, link_root: "str | None") -> "Path | None":
    """The file to read for catalog entry *path*, or ``None`` to skip it.

    A plain root-owned file is read as is. A symlink is followed only in a
    directory listed in :data:`SYMLINKED_DIR_ROOTS`, and only when it resolves
    to a root-owned file inside that directory's tree whose every parent is
    root-owned and not group/other-writable.
    """
    if not path.is_symlink():
        return path if path.is_file() and _secure_owner(path) else None
    if link_root is None:
        return None
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    base = Path(link_root)
    if base not in target.parents or not target.is_file():
        return None
    if not _secure_owner(target) or not secure_chain(target.parent):
        return None
    return target


def installed_apps(
    dirs: "tuple[str, ...]" = SYSTEM_APPLICATION_DIRS,
    link_roots: "dict[str, str] | None" = None,
) -> "tuple[DesktopEntry, ...]":
    roots = SYMLINKED_DIR_ROOTS if link_roots is None else link_roots
    seen: dict[str, DesktopEntry] = {}
    for directory in dirs:
        root = Path(directory)
        if not root.is_dir() or not secure_chain(root):
            continue
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".desktop"):
                continue
            path = _entry_file(root / name, roots.get(directory))
            if path is None:
                continue
            desktop_id = name[: -len(".desktop")]
            if desktop_id in seen:
                continue
            entry = parse_entry(path, desktop_id)
            if entry is not None:
                seen[desktop_id] = entry
    return tuple(seen.values())


def resolve_program(program: str) -> str:
    """The absolute, root-owned program *program* names, or raise ``ComputerUseError``."""
    if os.path.isabs(program):
        candidate: "str | None" = program
    else:
        candidate = shutil.which(program, path=SYSTEM_PATH)
    if not candidate:
        raise ValueError("not found on the system path")
    real = Path(os.path.realpath(candidate))
    if not real.is_file() or not os.access(real, os.X_OK):
        raise ValueError("not an executable file")
    if not secure_chain(real):
        raise ValueError("owned by a non-root user or writable by others")
    return str(real)


def _matches(entry: DesktopEntry, wanted: str) -> bool:
    return wanted in (
        entry.name.casefold(),
        entry.desktop_id.casefold(),
    ) or entry.desktop_id.casefold().endswith("." + wanted)


def resolve_target(
    query: str, *, catalog: "tuple[DesktopEntry, ...] | None" = None
) -> "tuple[str, str]":
    """Resolve *query* to ``(target, display name)``, or raise.

    *target* is NUL-joined: the vetted program's real path (what is executed and
    what the ownership check judged), then the entry's own ``argv`` with its
    original ``argv[0]``. Some programs pick their mode from ``argv[0]`` (gvim
    is vim.gtk3 through an alternatives link, and starts its GUI only when
    called gvim), so the real path never replaces the name the entry gave.
    """
    entries = installed_apps() if catalog is None else catalog
    wanted = query.strip().casefold()
    exact = [e for e in entries if _matches(e, wanted)]
    if not exact:
        # A program name is a key only when one entry runs it: many entries share
        # a wrapper (env, flatpak, python3) or one suite program.
        exact = [e for e in entries if os.path.basename(e.argv[0]).casefold() == wanted]
        if len(exact) > 1:
            names = ", ".join(sorted(e.name for e in exact)[:MAX_SUGGESTIONS])
            raise AmbiguousLaunchTarget(names, len(exact))
    if not exact:
        prefixed = [e for e in entries if e.name.casefold().startswith(wanted)]
        if len(prefixed) > 1:
            names = ", ".join(sorted(e.name for e in prefixed)[:MAX_SUGGESTIONS])
            raise AmbiguousLaunchTarget(names, len(prefixed))
        exact = prefixed
    if not exact:
        near = sorted({e.name for e in entries if wanted in e.name.casefold()})
        if not entries and os.path.isdir(NIXOS_PROFILE_APPLICATIONS):
            raise ComputerUseError(
                ERR_LAYOUT_UNSUPPORTED.format(
                    query=query, path=NIXOS_PROFILE_APPLICATIONS, tool=TOOL_LIST_APPS
                )
            )
        raise NoSuchLaunchTarget(", ".join(near[:MAX_SUGGESTIONS]))
    entry = exact[0]
    if entry.terminal_emulator:
        raise ComputerUseError(ERR_TERMINAL.format(name=entry.name))
    try:
        program = resolve_program(entry.argv[0])
    except ValueError as exc:
        raise ComputerUseError(ERR_UNSAFE_PROGRAM.format(name=entry.name, detail=exc)) from exc
    return "\0".join((program, *entry.argv)), entry.name


def _wrapped(argv: "list[str]", start: int) -> "str | None":
    """The first argument at or after *start* that is not an option or ``VAR=value``."""
    for arg in argv[start:]:
        if arg.startswith("-") or "=" in arg:
            continue
        return arg
    return None


def launch_key(argv: "list[str] | tuple[str, ...]") -> str:
    """The identity a launched app's window carries, from its vetted argv.

    Usually the program's basename. A desktop entry may start the app through a
    wrapper, whose own name no window carries, so the wrapped app is named
    instead: ``env VAR=value prog`` and ``snap run name`` give that program's
    basename (a Snap's window process is the program itself), and ``flatpak run
    <app-id>`` gives the app id, which :func:`flatpak_app_id` reads back from the
    window's process.
    """
    args = list(argv)
    if not args:
        return ""
    prog = os.path.basename(args[0])
    if prog == "env":
        inner = _wrapped(args, 1)
        return os.path.basename(inner) if inner else prog
    if prog in ("snap", "flatpak") and len(args) > 1 and args[1] == "run":
        inner = _wrapped(args, 2)
        if inner:
            return inner if prog == "flatpak" else os.path.basename(inner)
    return prog


def executed_name(target: str) -> str:
    """The name ``/proc`` reports for the process a direct launch of *target* starts.

    *target* is :func:`resolve_target`'s, so its first field is the vetted
    program's real path. An entry that starts that program directly runs that
    file, and its process reports the file's own name even when the entry calls
    it by a link: gvim runs as vim.gtk3. A wrapped entry runs another program, so
    ``""`` is returned and :func:`launch_key` alone names it.
    """
    program, _, rest = target.partition("\0")
    argv = rest.split("\0") if rest else []
    if not program or not argv or launch_key(argv) != os.path.basename(argv[0]):
        return ""
    return os.path.basename(program)


def _named_programs(target: str) -> list[str]:
    """The programs *target* names: the vetted path, ``argv[0]``, and the program an
    ``env`` wrapper runs."""
    program, _, rest = target.partition("\0")
    argv = rest.split("\0") if rest else []
    named = [program]
    if argv:
        named.append(argv[0])
        if os.path.basename(argv[0]) == "env":
            inner = _wrapped(argv, 1)
            if inner:
                named.append(inner)
    return named


def runs_own_sandbox(target: str) -> bool:
    """Whether *target* starts its app through Flatpak or Snap.

    Either one runs the app in a sandbox of its own, which reaches the display and the
    session bus by a socket path, so the private desktop refuses both. *target* is
    :func:`resolve_target`'s: the vetted program's real path, then the entry's argv.
    Each program it names (that path, ``argv[0]``, and the program an ``env`` wrapper
    runs) is judged by its name and by its path: the real path names Snap's own
    program even for a ``/snap/bin`` link, and an entry Snap exports runs its
    ``/snap/bin`` link through ``env``.
    """
    return any(
        os.path.basename(path) in _OWN_SANDBOX_RUNNERS or path.startswith(_SNAP_ROOTS)
        for path in _named_programs(target)
    )


def _launched_argv(target: str) -> tuple[str, list[str]]:
    """The vetted program *target* ends up running (or ``""``) and its argv, past ``env``."""
    program, *argv = target.split("\0")
    if argv and os.path.basename(argv[0]) == "env":
        inner = _wrapped(argv, 1)
        if inner is None:
            return "", []
        argv = argv[argv.index(inner) :]
        try:
            program = resolve_program(inner)
        except ValueError:
            program = ""  # resolve_target vetted only env, so this file is never opened.
    return program, argv


def _interpreter_family(names: frozenset[str]) -> str:
    """The known interpreter one of *names* is, less version and build (``3.13t``), or ``""``."""
    families = (re.sub(r"\d[\d.]*[tdmu]*(-dbg)?$", "", name) for name in names)
    return next((family for family in families if family in _INTERPRETERS), "")


def _script_word(argv: list[str], names: frozenset[str]) -> str:
    """The first word after ``argv[0]``, an interpreter called *names*, that is no option.

    That is the script, the jar or a class. ``""`` when a module, code or stdin runs, or
    when the word follows an unlisted ``--option``, whose value it may be.
    """
    takes_value, no_script = _INTERPRETERS.get(_interpreter_family(names), ("", r"(?!)"))
    words = iter(argv[1:])
    unsure = False
    for word in words:
        if word == "--" or re.match(no_script, word):
            return next(words, "") if word == "--" else ""
        if word in takes_value.split():
            next(words, None)
            unsure = False
        elif not word or word.startswith("-"):
            unsure = word[:2] == "--" and "=" not in word and word != "--debug"
        else:
            return "" if unsure else word
    return ""


def _shebang_interpreter(program: str) -> str:
    """The interpreter *program*'s ``#!`` line names, past ``env``, or ``""``."""
    try:
        head = bounded_read_regular_file(program, _SHEBANG_BYTES)
    except OSError:
        return ""
    words = os.fsdecode(head.split(b"\n", 1)[0][2:]).split() if head[:2] == b"#!" else []
    if words and os.path.basename(words[0]) == "env":
        return _wrapped(words, 1) or ""
    return words[0] if words else ""


def launched_script(target: str) -> "LaunchScript | None":
    """The script *target* (:func:`resolve_target`'s) runs through an interpreter.

    Either the entry starts a known interpreter on it, or its program is a ``#!``
    file. ``None`` for any other program, whose own name its process reports.
    """
    program, argv = _launched_argv(target)
    if not argv:
        return None
    names = frozenset({os.path.basename(argv[0]), os.path.basename(program or argv[0])})
    if _interpreter_family(names):
        word = _script_word(argv, names)
        # A module, class or relative path can be another app elsewhere: it matches nothing.
        known = {word, os.path.realpath(word)} if word.startswith("/") else ()
        return LaunchScript(words=frozenset(known), interpreters=names, interpreter_led=True)
    interpreter = program and _shebang_interpreter(program)
    if not interpreter:
        return None
    real = os.path.realpath(shutil.which(interpreter, path=SYSTEM_PATH) or interpreter)
    return LaunchScript(
        words=frozenset({program, shutil.which(argv[0], path=SYSTEM_PATH) or program}),
        interpreters=frozenset({os.path.basename(interpreter), os.path.basename(real)}),
    )


def runs_script(script: "LaunchScript | None", pid: int, *, proc_root: str = "/proc") -> bool:
    """Whether *pid* is one of *script*'s interpreters running that script.

    Both are required: an editor with the script open names it on its command line
    too. The path is compared as text, so a path a process chose is never opened.
    """
    if script is None or exe_name(pid, proc_root=proc_root) not in script.interpreters:
        return False
    try:
        raw = bounded_read_regular_file(f"{proc_root}/{pid}/cmdline", _CMDLINE_BYTES)
    except OSError:
        return False
    return _script_word(os.fsdecode(raw).split("\0"), script.interpreters) in script.words


def target_identity(target: str, display: str) -> LaunchIdentity:
    return LaunchIdentity(
        display=display,
        key=launch_key(target.split("\0")[1:]),
        script=launched_script(target),
    )


def exe_name(pid: int, *, proc_root: str = "/proc") -> str:
    """The basename of the program file *pid* runs (``/proc/<pid>/exe``), or ``""``.

    A program file replaced while it runs, as a package upgrade does, reads with a
    ``" (deleted)"`` suffix, which is taken off.
    """
    if pid <= 0:
        return ""
    try:
        target = os.readlink(os.path.join(proc_root, str(pid), "exe"))
    except OSError:
        return ""
    if target.endswith(_DELETED_SUFFIX):
        target = target[: -len(_DELETED_SUFFIX)]
    return os.path.basename(target)


def spawned_session(pid: int, *, proc_root: str = "/proc") -> tuple[int, int] | None:
    """``(pid, start ticks)`` of a process :func:`spawn_detached` just started, or None.

    It leads a session of its own (``start_new_session``), so its session id is its pid;
    the start time tells it from a later process that reuses the number.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    stat = platform_compat.read_proc_stat(pid, proc_root=Path(proc_root))
    if stat is None or stat.session != pid or stat.start_ticks is None:
        return None
    return pid, stat.start_ticks


#: Interpreters of a ``#!`` wrapper that execs the real program: once it has, no
#: process names the wrapper, so the launch's name and script never match.
_SHELL_INTERPRETERS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "mksh"})


def identified_only_by_session(script: "LaunchScript | None") -> bool:
    """Whether a launch running *script* may be found by no name or script.

    True for an interpreter entry whose script identifies nothing (a module, a class,
    a relative path) and for a ``#!`` shell wrapper, which may exec a program by
    another name. Only such a launch, when nothing matched by name or script, is found
    by the session its own start led (:func:`in_spawned_session`).
    """
    if script is None:
        return False
    if script.interpreter_led:
        return not script.words
    return bool(script.interpreters & _SHELL_INTERPRETERS)


#: The clock the post-start window wait reads (``backend.await_launched_window``).
_monotonic = time.monotonic


def session_match_due(started_at: float, timeout: float = LAUNCH_WINDOW_TIMEOUT_SECS) -> bool:
    """Whether the window wait a start at *started_at* began is in its last poll.

    The session is asked only then: until the wait ends, the name or script may still
    find the window, and must, as it would without the session.
    """
    return _monotonic() >= started_at + timeout - LAUNCH_POLL_INTERVAL_SECS


def launched_session_windows(apps: "Sequence[AppRef]", leaders: "Collection[int]") -> list[AppRef]:
    """Which of *apps* (windows in a launch's session) stand for the launched app.

    The leader's own windows when it has one: it is the process the launch started, or
    the program it execs. Else the windows of the one other process with any, and none
    when several processes have windows: another app the launched one started (a
    browser it opened) is not taken for it by listing order.
    """
    own = [app for app in apps if app.pid in leaders]
    if own:
        return own
    return list(apps) if len({app.pid for app in apps}) == 1 else []


def in_spawned_session(
    pid: int, sessions: "Collection[tuple[int, int]]", *, proc_root: str = "/proc"
) -> bool:
    """Whether *pid* belongs to one of *sessions* (from :func:`spawned_session`).

    The session's leader must still be the process that was started: once it is gone,
    its session does not stand for the launch.
    """
    if not sessions or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    stat = platform_compat.read_proc_stat(pid, proc_root=Path(proc_root))
    if stat is None or stat.session is None:
        return False
    return any(
        stat.session == leader and spawned_session(leader, proc_root=proc_root) == (leader, started)
        for leader, started in sessions
    )


def flatpak_app_id(pid: int, *, proc_root: str = "/proc") -> str:
    """The Flatpak app id *pid* runs as (``name=`` in its ``.flatpak-info``), or ``""``.

    Flatpak writes that file into every sandbox it starts; a process outside a
    Flatpak sandbox has none. The path is inside the process's own root, which it
    controls, so a FIFO there must not park the caller: only a regular file is read.
    *proc_root* is where ``/proc`` is read, for tests.
    """
    if pid <= 0:
        return ""
    info = os.path.join(proc_root, str(pid), "root", ".flatpak-info")
    try:
        text = bounded_read_regular_file(info, _FLATPAK_INFO_BYTES).decode(
            "utf-8", errors="replace"
        )
    except OSError:
        return ""
    in_application = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_application = stripped == "[Application]"
        elif in_application and stripped.startswith("name="):
            return stripped[len("name=") :].strip()
    return ""


def spawn_env(base: Mapping[str, str]) -> dict[str, str]:
    """The environment a launched app starts with, from the gateway's *base*.

    The desktop allowlist of :func:`desktop_env.desktop_env` alone, so the app never
    inherits ``NO_AT_BRIDGE`` or another switch's bridge-off value and starts with
    its accessibility bridge on, and
    ``PATH`` is :data:`SYSTEM_PATH`, never the gateway's: a bare name inside a
    root-owned launcher must not resolve to a file the agent wrote. Both Linux
    launch paths, the built-in driver's and the downloaded driver's, build it here.
    """
    return {**desktop_env.desktop_env(base), "PATH": SYSTEM_PATH}


def _listener(address: str) -> "tuple[int, int] | None":
    """``(pid, uid)`` of the process that listens at unix *address*, ``None`` when
    nothing listens there, and pid ``0`` when the kernel does not say who does or the
    connect fails any other way, as to a listener whose queue is full. The connect
    never waits, and nothing is sent."""
    family = getattr(socket, "AF_UNIX", None)
    if family is None:
        return None
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setblocking(False)
        try:
            sock.connect(address)
        except (FileNotFoundError, ConnectionRefusedError):
            return None
        except OSError:
            return (0, -1)
        return platform_compat.unix_socket_peer_credentials(sock) or (0, -1)


def _flatpak_display_refusal(target: str, env: Mapping[str, str]) -> str:
    """Why a Flatpak *target* must not start on *env*'s X11 display, or ``""``.

    Flatpak hands its app the display's socket file, not the abstract name every
    other client reaches first, and the file sits in a directory every account can
    write. So when the abstract name answers, a listener at the file must be the same
    process: both numbers are the kernel's record of each ``listen()``, and another
    process's can match the X server's only if the number was reused between the two.
    Without an abstract name every client reaches the file, and with nothing listening
    at the file the app reaches no one through it, so either launch is left as it is;
    so is a Wayland session, which this does not check.
    """
    if not any(os.path.basename(path) == "flatpak" for path in _named_programs(target)):
        return ""
    if desktop_session.env_facts(env).wayland:
        return ""
    try:
        number = x11_wire.parse_display(env.get("DISPLAY", "")).number
    except x11_wire.X11DisplayError:
        return ""
    path = os.path.join(x11_wire.X11_UNIX_DIR, f"X{number}")
    # The file first: with nothing listening there the abstract name is never
    # connected to, as an X server with no other client resets when that closes.
    held = _listener(path)
    if held is None:
        return ""
    server = _listener("\0" + path)
    if server is None:
        return ""
    if server[0] <= 0 or held[0] <= 0:
        detail = _DISPLAY_FILE_UNKNOWN
    elif held != server:
        detail = _DISPLAY_FILE_OTHER
    else:
        return ""
    return ERR_FLATPAK_DISPLAY.format(name=launch_key(target.split("\0")[1:]), detail=detail)


def spawn_detached(target: str, env: Mapping[str, str]) -> "subprocess.Popen[bytes]":
    """Start *target* (from :func:`resolve_target`) detached, with no extra arguments.

    Returns the started process, which leads a session of its own. A caller that keeps
    the object while it waits for the window keeps an exited leader unreaped, so its
    ``/proc`` entry still names the session (:func:`in_spawned_session`).

    *env* is the whole environment the app gets (:func:`spawn_env`); nothing of the
    gateway's own environment is inherited. A Flatpak app whose X11 display socket
    file is not the X server's own is refused (:func:`_flatpak_display_refusal`).
    """
    refusal = _flatpak_display_refusal(target, env)
    if refusal:
        raise ComputerUseError(refusal)
    program, *argv = target.split("\0")
    child = subprocess.Popen(  # noqa: S603 - argv is a vetted, root-owned desktop entry
        argv or [program],
        executable=program,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        cwd=os.path.expanduser("~"),
        env=env,
    )
    return child


__all__ = [
    "DesktopEntry",
    "SYSTEM_APPLICATION_DIRS",
    "exe_name",
    "executed_name",
    "flatpak_app_id",
    "identified_only_by_session",
    "in_spawned_session",
    "installed_apps",
    "launch_key",
    "launched_script",
    "launched_session_windows",
    "parse_entry",
    "resolve_program",
    "resolve_target",
    "runs_own_sandbox",
    "runs_script",
    "session_match_due",
    "spawn_detached",
    "spawn_env",
    "spawned_session",
    "strip_field_codes",
    "target_identity",
]
